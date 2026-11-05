#!/usr/bin/env python3
"""
==============================================================================
Children Observer — Violence Detection Studio
Robust Real-Time Live Streaming Inference Engine (PyTorch model_20.pt / ONNX)
==============================================================================
"""

import os
import sys
import time
import queue
import argparse
import threading
from collections import deque
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import cv2
import numpy as np
from PIL import Image, ImageTk

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, "..", "..", "..", ".."))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import torch
import torch.nn.functional as F
from model_utils import Net, load_movinet_classifier

DEFAULT_MODEL_PT = os.path.join(SCRIPT_DIR, "model_20.pt")
DEFAULT_WEIGHTS_DIR = os.path.join(SCRIPT_DIR, "movinet_weights")
DEFAULT_MODEL_ONNX = os.path.join(SCRIPT_DIR, "model_int8.onnx")

CANDIDATE_DATASET_DIRS = [
    os.path.join(SCRIPT_DIR, "..", "..", "..", "archive", "SCVD", "SCVD_converted", "Test"),
    os.path.join(SCRIPT_DIR, "..", "..", "..", "archive", "SCVD", "SCVD_converted_sec_split", "Test"),
    os.path.join(SCRIPT_DIR, "..", "..", "..", "archive", "Real Life Violence Dataset"),
    os.path.join(SCRIPT_DIR, "..", "..", "..", "archive", "SCVD"),
    SCRIPT_DIR,
    os.path.join(SCRIPT_DIR, "..", "..", "..", "archive"),
    os.path.join(PROJECT_ROOT, "module_ai_core", "violence_detection", "archive"),
]

def find_default_dataset_dir():
    for d in CANDIDATE_DATASET_DIRS:
        if os.path.exists(d):
            return os.path.abspath(d)
    return SCRIPT_DIR


class PyTorchInferenceEngine:
    def __init__(self, model_pt=DEFAULT_MODEL_PT, weights_dir=DEFAULT_WEIGHTS_DIR, device=None):
        self.name = f"PyTorch Native ({os.path.basename(model_pt)})"
        self.device = device or ("cuda:0" if torch.cuda.is_available() else "cpu")
        self.model = load_movinet_classifier(weights_dir, model_pt, str(self.device))
        self.model.eval()

        self._activations = []
        self._gradients = []
        self.supports_cam = False
        self._setup_cam_hooks()

    def _setup_cam_hooks(self):
        try:
            target_layer = self.model.backbone.conv7
            target_layer.register_forward_hook(lambda m, inp, out: self._activations.append(out))
            target_layer.register_full_backward_hook(lambda m, gin, gout: self._gradients.append(gout[0]))
            self.supports_cam = True
        except Exception as e:
            self.supports_cam = False

    def preprocess(self, frame_bgr):
        resized = cv2.resize(frame_bgr, (172, 172), interpolation=cv2.INTER_LINEAR)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        return torch.from_numpy(rgb).permute(2, 0, 1) # (3, H, W)

    def predict_clip(self, frames_list):
        t0 = time.perf_counter()
        clip = torch.stack(frames_list[:8], dim=1).unsqueeze(0).to(self.device).float()
        self.model.clean_activation_buffers()

        cam_map = None
        if self.supports_cam:
            self._activations.clear()
            self._gradients.clear()
            self.model.zero_grad()

            out = self.model(clip)
            score = out[0][0]
            prob_v = float(score.item())
            prob_v = max(0.0, min(1.0, prob_v))

            try:
                score.backward()
                if self._activations and self._gradients:
                    act = self._activations[0].detach()
                    grad = self._gradients[0].detach()
                    weights = torch.mean(grad, dim=(3, 4), keepdim=True)
                    cam = torch.sum(weights * act, dim=1)
                    cam = F.relu(cam)
                    cam_last = cam[0, -1].cpu().numpy()
                    c_min, c_max = cam_last.min(), cam_last.max()
                    if c_max > c_min + 1e-8:
                        cam_map = (cam_last - c_min) / (c_max - c_min)
                    else:
                        cam_map = np.zeros_like(cam_last)
            except Exception:
                cam_map = None
        else:
            with torch.no_grad():
                out = self.model(clip)
                prob_v = float(out[0][0].item())
                prob_v = max(0.0, min(1.0, prob_v))

        lat = (time.perf_counter() - t0) * 1000.0
        return 1.0 - prob_v, prob_v, lat, cam_map


class ONNXInferenceEngine:
    def __init__(self, model_path=DEFAULT_MODEL_ONNX):
        import onnxruntime as ort
        self.name = f"ONNX Runtime ({os.path.basename(model_path)})"
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 4
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        
        providers = [p for p in ["CUDAExecutionProvider", "CPUExecutionProvider"] if p in ort.get_available_providers()] or ["CPUExecutionProvider"]
        self.session = ort.InferenceSession(model_path, sess_options=opts, providers=providers)
        self.in_name = self.session.get_inputs()[0].name
        self.out_name = self.session.get_outputs()[0].name
        self.device = self.session.get_providers()[0]

    def preprocess(self, frame_bgr):
        resized = cv2.resize(frame_bgr, (172, 172), interpolation=cv2.INTER_LINEAR)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        return np.transpose(rgb, (2, 0, 1))

    def predict_clip(self, frames_list):
        t0 = time.perf_counter()
        clip = np.expand_dims(np.stack(frames_list[:8], axis=1), axis=0).astype(np.float32)
        out = self.session.run([self.out_name], {self.in_name: clip})[0]
        lat = (time.perf_counter() - t0) * 1000.0
        
        prob_v = float(out[0][0])
        prob_v = max(0.0, min(1.0, prob_v))
        return 1.0 - prob_v, prob_v, lat, None


class ViolenceDetectorGUI:
    def __init__(self, root, prefer_engine="pytorch"):
        self.root = root
        self.root.title("Children Observer — Live Violence Detector")
        self.root.geometry("1220x740")
        self.root.minsize(980, 620)
        
        # Neutral Slate Dark Palette
        self.C_BG = "#0f172a"       # Slate 900
        self.C_PANEL = "#1e293b"    # Slate 800
        self.C_CARD = "#334155"     # Slate 700
        self.C_TEXT = "#f8fafc"     # Slate 50
        self.C_MUTED = "#94a3b8"    # Slate 400
        self.C_ACCENT = "#38bdf8"   # Sky 400
        self.C_SAFE = "#22c55e"     # Green 500
        self.C_DANGER = "#ef4444"   # Red 500
        self.root.configure(bg=self.C_BG)

        # Thread-safe result queue
        self.result_queue = queue.Queue()

        # Engine initialization
        self.prefer_engine = prefer_engine
        self.weights_dir = DEFAULT_WEIGHTS_DIR
        self.model_pt_path = DEFAULT_MODEL_PT
        self.model_onnx_path = DEFAULT_MODEL_ONNX
        self.dataset_dir = find_default_dataset_dir()
        
        self.engine = None
        self.init_engine(prefer_engine)

        # Playback State
        self.cap = None
        self.video_path = None
        self.is_playing = False
        self.is_webcam = False
        self.current_frame_idx = 0
        self.total_frames = 0
        self.fps = 30.0
        self.playback_speed = 1.0
        
        self.clip_length = 8
        self.frame_stride = 4
        self.infer_step = 2
        
        self.frame_ring = deque(maxlen=self.clip_length * self.frame_stride)
        self.live_waveform_points = []
        self.current_video_max_prob = 0.0
        
        self.last_prob_v = 0.0
        self.last_latency_ms = 0.0
        self.inference_count = 0
        self.is_inferring = False
        self.pulse_state = False
        self.history_events = []
        
        # CAM & Bounding Box State
        self.show_bbox_var = tk.BooleanVar(value=True)
        self.show_heatmap_var = tk.BooleanVar(value=False)
        self.cam_thresh_var = tk.DoubleVar(value=0.45)
        self.last_cam_map = None

        self.disp_scale = 1.0
        self.disp_pad_x = 0
        self.disp_pad_y = 0
        self.disp_w = 640
        self.disp_h = 480
        self.current_raw_frame = None
        self.is_running = True

        self.setup_ui()
        
        if self.dataset_dir and os.path.exists(self.dataset_dir):
            self.refresh_dataset_list()
            
        self.root.after(20, self.gui_loop)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def init_engine(self, engine_type="pytorch"):
        try:
            if engine_type == "pytorch" and os.path.exists(self.model_pt_path):
                self.engine = PyTorchInferenceEngine(self.model_pt_path, self.weights_dir)
            elif os.path.exists(self.model_onnx_path):
                self.engine = ONNXInferenceEngine(self.model_onnx_path)
            else:
                self.engine = PyTorchInferenceEngine(self.model_pt_path, self.weights_dir)
        except Exception as e:
            print(f"[Engine Init Error] {e}")
            if os.path.exists(self.model_onnx_path):
                self.engine = ONNXInferenceEngine(self.model_onnx_path)

    def setup_ui(self):
        # ---------------- TOP APP BAR ----------------
        top_bar = tk.Frame(self.root, bg="#0b1120", height=40, padx=14)
        top_bar.pack(fill="x")
        
        tk.Label(
            top_bar, text="🛡️ Children Observer — Violence Detector",
            font=("Segoe UI", 11, "bold"), fg=self.C_TEXT, bg="#0b1120"
        ).pack(side="left", pady=8)

        engine_title = self.engine.name if self.engine else "Engine: None"
        self.engine_lbl = tk.Label(
            top_bar, text=f"• {engine_title}",
            font=("Segoe UI", 9), fg=self.C_MUTED, bg="#0b1120"
        )
        self.engine_lbl.pack(side="left", padx=16, pady=8)

        change_btn = tk.Button(
            top_bar, text="Select Model (.pt / .onnx)...", font=("Segoe UI", 8),
            bg=self.C_CARD, fg=self.C_TEXT, activebackground=self.C_PANEL, relief="flat", padx=8, pady=2,
            command=self.browse_model
        )
        change_btn.pack(side="right", pady=6)

        # ---------------- MAIN CONTENT SPLIT ----------------
        content = tk.Frame(self.root, bg=self.C_BG, padx=8, pady=8)
        content.pack(fill="both", expand=True)

        # 1. LEFT: Video Library (260px)
        left_col = tk.Frame(content, bg=self.C_PANEL, width=260, padx=8, pady=8)
        left_col.pack(side="left", fill="y", padx=(0, 8))
        left_col.pack_propagate(False)
        self.setup_left_col(left_col)

        # 2. RIGHT: Real-time Monitor & Waveform (280px)
        right_col = tk.Frame(content, bg=self.C_PANEL, width=280, padx=10, pady=8)
        right_col.pack(side="right", fill="y", padx=(8, 0))
        right_col.pack_propagate(False)
        self.setup_right_col(right_col)

        # 3. CENTER: Video Player Canvas & Controls
        center_col = tk.Frame(content, bg=self.C_PANEL, padx=8, pady=8)
        center_col.pack(side="left", fill="both", expand=True)
        self.setup_center_col(center_col)

    def setup_left_col(self, parent):
        tk.Label(parent, text="Video Library", font=("Segoe UI", 10, "bold"), fg=self.C_TEXT, bg=self.C_PANEL).pack(anchor="w", pady=(0, 6))

        # Search Bar
        search_f = tk.Frame(parent, bg=self.C_CARD, padx=6, pady=3)
        search_f.pack(fill="x", pady=(0, 6))
        tk.Label(search_f, text="🔍", bg=self.C_CARD, fg=self.C_MUTED, font=("Segoe UI", 8)).pack(side="left")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *a: self.refresh_dataset_list())
        search_ent = tk.Entry(search_f, textvariable=self.search_var, bg=self.C_CARD, fg=self.C_TEXT, font=("Segoe UI", 9), bd=0, insertbackground="white")
        search_ent.pack(side="left", fill="x", expand=True, padx=4)

        # Filter Tabs (All / Violence / Safe)
        filt_f = tk.Frame(parent, bg=self.C_PANEL)
        filt_f.pack(fill="x", pady=(0, 6))
        self.dataset_filter = tk.StringVar(value="All")
        for text, val in [("All", "All"), ("Violent", "Violence"), ("Safe", "NonViolence")]:
            btn = tk.Radiobutton(
                filt_f, text=text, value=val, variable=self.dataset_filter,
                indicatoron=False, font=("Segoe UI", 8), bg=self.C_CARD, fg=self.C_MUTED,
                selectcolor="#0284c7", activebackground="#0284c7", activeforeground="white",
                command=self.refresh_dataset_list, padx=6, pady=2
            )
            btn.pack(side="left", fill="x", expand=True, padx=1)

        # Video Listbox
        list_f = tk.Frame(parent, bg=self.C_CARD)
        list_f.pack(fill="both", expand=True, pady=(0, 6))
        
        scroll = tk.Scrollbar(list_f)
        scroll.pack(side="right", fill="y")
        
        self.video_listbox = tk.Listbox(
            list_f, bg="#0b1120", fg=self.C_TEXT, font=("Segoe UI", 9),
            selectbackground="#0284c7", selectforeground="#ffffff",
            highlightthickness=0, bd=0, yscrollcommand=scroll.set
        )
        self.video_listbox.pack(side="left", fill="both", expand=True)
        scroll.config(command=self.video_listbox.yview)
        self.video_listbox.bind("<<ListboxSelect>>", lambda e: self.load_selected_video())

        self.count_lbl = tk.Label(parent, text="0 videos", font=("Segoe UI", 8), fg=self.C_MUTED, bg=self.C_PANEL)
        self.count_lbl.pack(anchor="w", pady=(0, 6))

        # Bottom Buttons
        btn_open = tk.Button(parent, text="📂 Open Custom Video...", font=("Segoe UI", 9), bg=self.C_CARD, fg=self.C_TEXT, relief="flat", pady=4, command=self.browse_custom_video)
        btn_open.pack(fill="x", pady=2)

        btn_cam = tk.Button(parent, text="📷 Live Camera Stream", font=("Segoe UI", 9), bg=self.C_CARD, fg=self.C_TEXT, relief="flat", pady=4, command=self.start_webcam)
        btn_cam.pack(fill="x", pady=2)

    def setup_center_col(self, parent):
        # Video Canvas
        self.canvas_frame = tk.Frame(parent, bg="#000000")
        self.canvas_frame.pack(fill="both", expand=True)
        
        self.canvas = tk.Canvas(self.canvas_frame, bg="#000000", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.on_canvas_resize)

        # Timeline Seekbar
        seek_f = tk.Frame(parent, bg=self.C_PANEL, pady=4)
        seek_f.pack(fill="x")
        
        self.time_lbl = tk.Label(seek_f, text="00:00 / 00:00", font=("Segoe UI", 9), fg=self.C_MUTED, bg=self.C_PANEL)
        self.time_lbl.pack(side="left", padx=4)
        
        self.seek_var = tk.DoubleVar(value=0)
        self.seek_scale = tk.Scale(
            seek_f, variable=self.seek_var, from_=0, to=100, orient="horizontal",
            showvalue=False, bg=self.C_PANEL, fg=self.C_ACCENT, activebackground="#38bdf8",
            troughcolor=self.C_CARD, highlightthickness=0, bd=0, command=self.on_seek
        )
        self.seek_scale.pack(side="left", fill="x", expand=True, padx=6)
        
        self.frame_num_lbl = tk.Label(seek_f, text="Frame: 0", font=("Segoe UI", 9), fg=self.C_MUTED, bg=self.C_PANEL)
        self.frame_num_lbl.pack(side="right", padx=4)

        # Player Controls Bar
        ctrl_f = tk.Frame(parent, bg=self.C_PANEL, pady=2)
        ctrl_f.pack(fill="x")

        self.play_btn = tk.Button(ctrl_f, text="▶ Play", font=("Segoe UI", 9, "bold"), bg="#0284c7", fg="white", relief="flat", width=8, command=self.toggle_play)
        self.play_btn.pack(side="left", padx=2)

        tk.Button(ctrl_f, text="⏮ -1", font=("Segoe UI", 8), bg=self.C_CARD, fg=self.C_TEXT, relief="flat", command=lambda: self.step_frame(-1)).pack(side="left", padx=2)
        tk.Button(ctrl_f, text="+1 ⏭", font=("Segoe UI", 8), bg=self.C_CARD, fg=self.C_TEXT, relief="flat", command=lambda: self.step_frame(1)).pack(side="left", padx=2)

        self.loop_var = tk.BooleanVar(value=True)
        tk.Checkbutton(ctrl_f, text="Loop", variable=self.loop_var, font=("Segoe UI", 8), bg=self.C_PANEL, fg=self.C_MUTED, selectcolor=self.C_BG, activebackground=self.C_PANEL).pack(side="left", padx=6)

        tk.Frame(ctrl_f, bg=self.C_CARD, width=1, height=18).pack(side="left", padx=6)

        tk.Label(ctrl_f, text="Threshold:", font=("Segoe UI", 8), fg=self.C_MUTED, bg=self.C_PANEL).pack(side="left", padx=2)
        self.threshold_var = tk.DoubleVar(value=0.50)
        tk.Scale(
            ctrl_f, variable=self.threshold_var, from_=0.10, to=0.90, resolution=0.05,
            orient="horizontal", showvalue=True, bg=self.C_PANEL, fg=self.C_TEXT,
            activebackground=self.C_ACCENT, troughcolor=self.C_CARD, highlightthickness=0, bd=0, length=70,
            command=lambda v: self.redraw_waveform()
        ).pack(side="left", padx=2)

        tk.Frame(ctrl_f, bg=self.C_CARD, width=1, height=18).pack(side="left", padx=4)

        # Grad-CAM Attention Box & Heatmap Controls
        tk.Checkbutton(
            ctrl_f, text="📦 Model BBox", variable=self.show_bbox_var,
            font=("Segoe UI", 8, "bold"), bg=self.C_PANEL, fg=self.C_ACCENT,
            selectcolor=self.C_BG, activebackground=self.C_PANEL
        ).pack(side="left", padx=2)

        tk.Checkbutton(
            ctrl_f, text="🔥 Heatmap", variable=self.show_heatmap_var,
            font=("Segoe UI", 8), bg=self.C_PANEL, fg=self.C_MUTED,
            selectcolor=self.C_BG, activebackground=self.C_PANEL
        ).pack(side="left", padx=2)

        tk.Label(ctrl_f, text="Sens:", font=("Segoe UI", 8), fg=self.C_MUTED, bg=self.C_PANEL).pack(side="left", padx=(2, 0))
        tk.Scale(
            ctrl_f, variable=self.cam_thresh_var, from_=0.20, to=0.80, resolution=0.05,
            orient="horizontal", showvalue=True, bg=self.C_PANEL, fg=self.C_TEXT,
            activebackground=self.C_ACCENT, troughcolor=self.C_CARD, highlightthickness=0, bd=0, length=60
        ).pack(side="left", padx=2)

        tk.Frame(ctrl_f, bg=self.C_CARD, width=1, height=18).pack(side="left", padx=4)

        tk.Label(ctrl_f, text="Speed:", font=("Segoe UI", 8), fg=self.C_MUTED, bg=self.C_PANEL).pack(side="left", padx=(2, 2))
        self.speed_var = tk.StringVar(value="1.0x")
        speed_cb = ttk.Combobox(ctrl_f, textvariable=self.speed_var, values=["0.5x", "1.0x", "1.5x", "2.0x"], width=4, state="readonly")
        speed_cb.pack(side="left", padx=2)
        speed_cb.bind("<<ComboboxSelected>>", self.on_speed_changed)

    def setup_right_col(self, parent):
        top_h = tk.Frame(parent, bg=self.C_PANEL)
        top_h.pack(fill="x", pady=(0, 4))
        
        tk.Label(top_h, text="Real-time Stream", font=("Segoe UI", 10, "bold"), fg=self.C_TEXT, bg=self.C_PANEL).pack(side="left")
        self.pulse_lbl = tk.Label(top_h, text="● INFERENCE", font=("Segoe UI", 8, "bold"), fg="#10b981", bg=self.C_PANEL)
        self.pulse_lbl.pack(side="right")

        # Main Status Badge
        self.status_badge = tk.Label(
            parent, text="[ SAFE ] 0.0%", font=("Segoe UI", 15, "bold"),
            bg="#14532d", fg="#86efac", pady=8, relief="flat"
        )
        self.status_badge.pack(fill="x", pady=(0, 6))

        # Live Progress Bar
        self.prob_bar = ttk.Progressbar(parent, orient="horizontal", length=240, mode="determinate")
        self.prob_bar.pack(fill="x", pady=(0, 10))

        # Waveform Canvas
        tk.Label(parent, text="Live Probability Waveform", font=("Segoe UI", 8, "bold"), fg=self.C_MUTED, bg=self.C_PANEL).pack(anchor="w")
        self.waveform_canvas = tk.Canvas(parent, bg="#0b1120", height=90, highlightthickness=0)
        self.waveform_canvas.pack(fill="x", pady=(2, 10))
        self.waveform_canvas.bind("<Configure>", lambda e: self.redraw_waveform())

        # Clean Metrics Table
        stats_f = tk.Frame(parent, bg=self.C_CARD, padx=8, pady=6)
        stats_f.pack(fill="x", pady=(0, 10))

        def add_metric(row, title):
            tk.Label(stats_f, text=title, font=("Segoe UI", 8), fg=self.C_MUTED, bg=self.C_CARD).grid(row=row, column=0, sticky="w", pady=1)
            lbl = tk.Label(stats_f, text="-", font=("Segoe UI", 8, "bold"), fg=self.C_TEXT, bg=self.C_CARD)
            lbl.grid(row=row, column=1, sticky="e", pady=1)
            stats_f.columnconfigure(0, weight=1)
            stats_f.columnconfigure(1, weight=1)
            return lbl

        self.lbl_peak = add_metric(0, "Peak Violence:")
        self.lbl_lat = add_metric(1, "Live Latency:")
        self.lbl_inferences = add_metric(2, "Inferences Done:")
        self.lbl_gt = add_metric(3, "Ground Truth:")

        # Alert History Log
        tk.Label(parent, text="Recent Events", font=("Segoe UI", 8, "bold"), fg=self.C_MUTED, bg=self.C_PANEL).pack(anchor="w")
        
        log_f = tk.Frame(parent, bg="#0b1120")
        log_f.pack(fill="both", expand=True, pady=(2, 0))
        
        self.event_list = tk.Listbox(
            log_f, bg="#0b1120", fg=self.C_TEXT, font=("Consolas", 8),
            selectbackground="#0284c7", selectforeground="white", highlightthickness=0, bd=0
        )
        self.event_list.pack(fill="both", expand=True)

    # --------------------------------------------------------------------------
    # DATASET SCAN & SELECTION
    # --------------------------------------------------------------------------
    def refresh_dataset_list(self):
        self.video_listbox.delete(0, tk.END)
        path = self.dataset_dir
        if not path or not os.path.exists(path):
            self.count_lbl.config(text="Directory not found.")
            return

        filter_mode = self.dataset_filter.get()
        query = self.search_var.get().lower().strip()
        extensions = (".mp4", ".avi", ".mkv", ".mov", ".webm")
        items = []

        local_test = os.path.join(SCRIPT_DIR, "video_test.mp4")
        if os.path.exists(local_test):
            items.append(("[V] video_test.mp4 (23.2s)", local_test, True))

        for root_dir, _, files in os.walk(path):
            rel = os.path.relpath(root_dir, path).lower()
            for f in files:
                if f.lower().endswith(extensions) and f != "video_test.mp4":
                    full_p = os.path.join(root_dir, f)
                    is_v = ("violence" in rel and "non" not in rel) or "fight" in rel
                    is_nv = any(x in rel for x in ["nonviolence", "non_violence", "normal"])

                    if filter_mode == "Violence" and not is_v:
                        continue
                    if filter_mode == "NonViolence" and not is_nv:
                        continue
                    if query and query not in f.lower():
                        continue

                    tag = "[V]" if is_v else "[Safe]" if is_nv else "[?]"
                    items.append((f"{tag} {f}", full_p, is_v))

        for disp_str, full_p, is_v in items:
            self.video_listbox.insert(tk.END, disp_str)

        self.matched_items = items
        self.count_lbl.config(text=f"{len(items)} videos")

    def load_selected_video(self):
        sel = self.video_listbox.curselection()
        if not sel or not hasattr(self, "matched_items") or sel[0] >= len(self.matched_items):
            return
        _, vid_path, is_v = self.matched_items[sel[0]]
        self.load_video(vid_path)

    def browse_custom_video(self):
        f = filedialog.askopenfilename(
            title="Open Video File",
            filetypes=[("Video files", "*.mp4 *.avi *.mkv *.mov *.webm"), ("All files", "*.*")],
            initialdir=self.dataset_dir or PROJECT_ROOT
        )
        if f:
            self.load_video(f)

    # --------------------------------------------------------------------------
    # VIDEO PLAYBACK & LIVE INFERENCE
    # --------------------------------------------------------------------------
    def load_video(self, video_path):
        self.stop_video()
        if not os.path.exists(video_path):
            return

        self.cap = cv2.VideoCapture(video_path)
        if not self.cap.isOpened():
            return

        self.video_path = video_path
        self.is_webcam = False
        self.total_frames = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT))
        self.fps = self.cap.get(cv2.CAP_PROP_FPS) or 30.0
        if self.fps <= 0 or self.fps > 120:
            self.fps = 30.0
            
        self.current_frame_idx = 0
        self.frame_ring.clear()
        self.live_waveform_points.clear()
        self.current_video_max_prob = 0.0
        self.inference_count = 0
        self.is_inferring = False
        self.last_cam_map = None
        while not self.result_queue.empty():
            try:
                self.result_queue.get_nowait()
            except Exception:
                break

        self.event_list.delete(0, tk.END)
        self.history_events.clear()
        
        self.seek_scale.config(to=max(1, self.total_frames - 1))
        self.seek_var.set(0)

        # Ground Truth label
        vl = video_path.lower()
        is_v = ("violence" in vl and "non" not in vl) or "fight" in vl
        self.lbl_gt.config(text="Violence" if is_v else "Normal / Safe")
        self.lbl_inferences.config(text="0")

        self.step_frame(0)
        self.toggle_play()

    def start_webcam(self):
        self.stop_video()
        self.cap = cv2.VideoCapture(0)
        if not self.cap.isOpened():
            messagebox.showerror("Camera Error", "Could not open webcam device.")
            return

        self.video_path = "Webcam:0"
        self.is_webcam = True
        self.total_frames = 1
        self.fps = 30.0
        self.current_frame_idx = 0
        self.frame_ring.clear()
        self.live_waveform_points.clear()
        self.current_video_max_prob = 0.0
        self.inference_count = 0
        self.is_inferring = False
        self.last_cam_map = None
        while not self.result_queue.empty():
            try:
                self.result_queue.get_nowait()
            except Exception:
                break

        self.lbl_gt.config(text="Live Camera")
        self.lbl_inferences.config(text="0")
        self.toggle_play()

    def stop_video(self):
        self.is_playing = False
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        self.play_btn.config(text="▶ Play", bg="#0284c7")
        self.prob_bar["value"] = 0
        self.last_prob_v = 0.0
        self.last_cam_map = None
        self.update_live_ui(0.0, 0.0)

    def toggle_play(self):
        if self.cap is None:
            if hasattr(self, "matched_items") and self.matched_items:
                self.load_video(self.matched_items[0][1])
            return

        self.is_playing = not self.is_playing
        if self.is_playing:
            self.play_btn.config(text="⏸ Pause", bg="#d97706")
        else:
            self.play_btn.config(text="▶ Play", bg="#0284c7")

    def step_frame(self, offset):
        if self.cap is None or self.is_webcam:
            return
        target_f = max(0, min(self.total_frames - 1, self.current_frame_idx + offset))
        try:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, target_f)
            ret, frame = self.cap.read()
        except Exception:
            ret, frame = False, None
        if ret and frame is not None and getattr(frame, 'size', 0) > 0:
            self.current_frame_idx = target_f
            self.seek_var.set(target_f)
            self.process_and_render_frame(frame)

    def on_seek(self, val):
        if self.cap is None or self.is_webcam:
            return
        target_f = int(float(val))
        try:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, target_f)
            ret, frame = self.cap.read()
        except Exception:
            ret, frame = False, None
        if ret and frame is not None and getattr(frame, 'size', 0) > 0:
            self.current_frame_idx = target_f
            self.process_and_render_frame(frame)
            self.redraw_waveform()

    def on_speed_changed(self, event=None):
        txt = self.speed_var.get().replace("x", "")
        try:
            self.playback_speed = float(txt)
        except ValueError:
            self.playback_speed = 1.0

    def on_canvas_resize(self, event):
        self.disp_w = max(100, event.width)
        self.disp_h = max(100, event.height)
        if self.current_raw_frame is not None:
            self.render_frame_to_canvas(self.current_raw_frame)

    def gui_loop(self):
        t_start = time.perf_counter()
        
        # 1. Drain background thread results into main thread
        while not self.result_queue.empty():
            try:
                res = self.result_queue.get_nowait()
                if len(res) == 6:
                    prob_nv, prob_v, lat_ms, frame_idx, current_sec, cam_map = res
                else:
                    prob_nv, prob_v, lat_ms, frame_idx, current_sec = res
                    cam_map = None
                self._on_infer_complete(prob_nv, prob_v, lat_ms, frame_idx, current_sec, cam_map)
            except Exception:
                break

        # 2. Advance video frame
        if self.is_playing and self.cap is not None and self.cap.isOpened():
            try:
                ret, frame = self.cap.read()
            except Exception:
                ret, frame = False, None
            if not ret or frame is None or getattr(frame, 'size', 0) == 0:
                if self.loop_var.get() and not self.is_webcam:
                    try:
                        self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                        self.current_frame_idx = 0
                        ret, frame = self.cap.read()
                    except Exception:
                        ret, frame = False, None
                else:
                    self.is_playing = False
                    self.play_btn.config(text="▶ Play", bg="#0284c7")
                    
            if ret and frame is not None and getattr(frame, 'size', 0) > 0:
                self.current_frame_idx = int(self.cap.get(cv2.CAP_PROP_POS_FRAMES)) if not self.is_webcam else self.current_frame_idx + 1
                self.seek_var.set(self.current_frame_idx)
                self.process_and_render_frame(frame)

        elapsed = (time.perf_counter() - t_start) * 1000.0
        target_ms = max(5, int((1000.0 / max(1.0, self.fps * self.playback_speed)) - elapsed))
        self.root.after(target_ms, self.gui_loop)

    def process_and_render_frame(self, frame_bgr):
        self.current_raw_frame = frame_bgr
        
        if self.engine is not None:
            tensor_chw = self.engine.preprocess(frame_bgr)
            self.frame_ring.append(tensor_chw)

            buf_len = len(self.frame_ring)
            if buf_len >= self.clip_length and (self.current_frame_idx % self.infer_step == 0 or self.current_frame_idx == self.total_frames):
                if not self.is_inferring:
                    ring_list = list(self.frame_ring)
                    req_len = (self.clip_length - 1) * self.frame_stride + 1
                    if buf_len >= req_len:
                        offset = buf_len - req_len
                        strided = [ring_list[offset + i * self.frame_stride] for i in range(self.clip_length)]
                    else:
                        sample_indices = np.linspace(0, buf_len - 1, self.clip_length, dtype=int)
                        strided = [ring_list[idx] for idx in sample_indices]
                    
                    cur_sec = self.current_frame_idx / max(1.0, self.fps)
                    self.is_inferring = True
                    threading.Thread(
                        target=self._async_infer_worker,
                        args=(strided, self.current_frame_idx, cur_sec),
                        daemon=True
                    ).start()

        self.render_frame_to_canvas(frame_bgr)

    def _async_infer_worker(self, frames_list, frame_idx, current_sec):
        try:
            res = self.engine.predict_clip(frames_list)
            if len(res) == 4:
                prob_nv, prob_v, lat_ms, cam_map = res
            else:
                prob_nv, prob_v, lat_ms = res
                cam_map = None
            if self.is_running:
                self.result_queue.put((prob_nv, prob_v, lat_ms, frame_idx, current_sec, cam_map))
        except Exception as e:
            pass
        finally:
            self.is_inferring = False

    def _on_infer_complete(self, prob_nv, prob_v, lat_ms, frame_idx, current_sec, cam_map=None):
        self.last_prob_v = prob_v
        self.last_latency_ms = lat_ms
        self.inference_count += 1
        if cam_map is not None:
            self.last_cam_map = cam_map
        
        if prob_v > self.current_video_max_prob:
            self.current_video_max_prob = prob_v
        
        self.live_waveform_points.append((frame_idx, current_sec, prob_v))
        if len(self.live_waveform_points) > 500:
            self.live_waveform_points.pop(0)

        # Pulse indicator toggle
        self.pulse_state = not self.pulse_state
        pulse_col = "#38bdf8" if self.pulse_state else "#10b981"
        self.pulse_lbl.config(text=f"● INFER ({lat_ms:.0f}ms)", fg=pulse_col)

        # Check Alert Threshold
        threshold = self.threshold_var.get()
        if prob_v >= threshold:
            time_str = f"{int(current_sec//60):02d}:{current_sec%60:04.1f}"
            alert_msg = f"[{time_str}] Violence ({prob_v*100:.1f}%)"
            now = time.time()
            if not self.history_events or (now - self.history_events[-1]["time"]) > 2.0:
                self.history_events.append({"time": now, "text": alert_msg})
                self.event_list.insert(0, alert_msg)

        self.update_live_ui(prob_v, lat_ms)
        self.redraw_waveform()

    def update_live_ui(self, prob_v, latency_ms):
        v_pct = prob_v * 100.0
        self.prob_bar["value"] = v_pct
        
        thresh = self.threshold_var.get()
        is_v = (prob_v >= thresh)
        
        if is_v:
            self.status_badge.config(text=f"[ VIOLENCE ] {v_pct:.1f}%", bg="#7f1d1d", fg="#fca5a5")
        else:
            self.status_badge.config(text=f"[ SAFE ] {v_pct:.1f}%", bg="#14532d", fg="#86efac")
            
        self.lbl_peak.config(text=f"{self.current_video_max_prob*100:.1f}%")
        self.lbl_lat.config(text=f"{latency_ms:.1f} ms")
        self.lbl_inferences.config(text=str(self.inference_count))

    def redraw_waveform(self):
        c = self.waveform_canvas
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 40 or h < 30:
            return
        
        c.delete("all")
        c.create_line(10, h // 2, w - 10, h // 2, fill="#1e293b", dash=(2, 2))
        
        thresh = self.threshold_var.get()
        thresh_y = int(h * (1.0 - thresh))
        c.create_line(10, thresh_y, w - 10, thresh_y, fill="#f59e0b", dash=(3, 2))

        if not self.live_waveform_points or self.total_frames <= 0:
            return

        tot_frames = max(1, self.total_frames)
        plot_w = w - 20
        
        coords = []
        for (f_idx, sec, p_v) in self.live_waveform_points:
            x = 10 + int((f_idx / tot_frames) * plot_w)
            y = int(h * (1.0 - max(0.0, min(1.0, p_v))))
            coords.append((x, y))

        if len(coords) >= 2:
            flat_coords = [val for pt in coords for val in pt]
            c.create_line(flat_coords, fill="#ef4444" if self.last_prob_v >= thresh else "#22c55e", width=2, smooth=True)

        curr_x = 10 + int((self.current_frame_idx / tot_frames) * plot_w)
        c.create_line(curr_x, 2, curr_x, h - 2, fill="#38bdf8", width=1)

    def render_frame_to_canvas(self, frame_bgr):
        orig_h, orig_w = frame_bgr.shape[:2]
        canvas_w = max(100, self.disp_w)
        canvas_h = max(100, self.disp_h)
        
        scale = min(canvas_w / max(1, orig_w), canvas_h / max(1, orig_h))
        scaled_w = max(1, int(orig_w * scale))
        scaled_h = max(1, int(orig_h * scale))
        
        pad_x = (canvas_w - scaled_w) // 2
        pad_y = (canvas_h - scaled_h) // 2
        
        self.disp_scale = scale
        self.disp_pad_x = pad_x
        self.disp_pad_y = pad_y

        disp_frame = frame_bgr.copy()
        thresh = self.threshold_var.get()
        is_v = (self.last_prob_v >= thresh)
        status_col = (0, 0, 235) if is_v else (0, 200, 0)

        # ---------------- Grad-CAM Attention Heatmap & Bounding Box Overlay ----------------
        if self.last_cam_map is not None:
            try:
                cam_upscaled = cv2.resize(self.last_cam_map, (orig_w, orig_h), interpolation=cv2.INTER_CUBIC)
                cam_smooth = cv2.GaussianBlur(cam_upscaled, (21, 21), 0)
                cam_smooth = np.clip(cam_smooth, 0.0, 1.0)

                # 1. Heatmap blend overlay
                if self.show_heatmap_var.get():
                    heatmap_bgr = cv2.applyColorMap((cam_smooth * 255).astype(np.uint8), cv2.COLORMAP_JET)
                    disp_frame = cv2.addWeighted(disp_frame, 0.70, heatmap_bgr, 0.30, 0)

                # 2. Model Grad-CAM Bounding Box
                if self.show_bbox_var.get():
                    cam_thresh = self.cam_thresh_var.get()
                    binary_mask = (cam_smooth >= cam_thresh).astype(np.uint8) * 255
                    cnts, _ = cv2.findContours(binary_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                    min_area = int(orig_w * orig_h * 0.015)

                    for c in cnts:
                        if cv2.contourArea(c) >= min_area:
                            x, y, w, h = cv2.boundingRect(c)
                            pad = 4
                            x = max(0, x - pad)
                            y = max(0, y - pad)
                            w = min(orig_w - x, w + pad * 2)
                            h = min(orig_h - y, h + pad * 2)

                            box_col = (0, 0, 235) if is_v else (245, 160, 30)

                            # Outer Bounding Rectangle
                            cv2.rectangle(disp_frame, (x, y), (x + w, y + h), box_col, 2)

                            # Corner accents for sleek AI detection aesthetic
                            k_len = min(18, max(4, w // 4), max(4, h // 4))
                            k_th = 3
                            cv2.line(disp_frame, (x, y), (x + k_len, y), box_col, k_th)
                            cv2.line(disp_frame, (x, y), (x, y + k_len), box_col, k_th)
                            cv2.line(disp_frame, (x + w, y), (x + w - k_len, y), box_col, k_th)
                            cv2.line(disp_frame, (x + w, y), (x + w, y + k_len), box_col, k_th)
                            cv2.line(disp_frame, (x, y + h), (x + k_len, y + h), box_col, k_th)
                            cv2.line(disp_frame, (x, y + h), (x, y + h - k_len), box_col, k_th)
                            cv2.line(disp_frame, (x + w, y + h), (x + w - k_len, y + h), box_col, k_th)
                            cv2.line(disp_frame, (x + w, y + h), (x + w, y + h - k_len), box_col, k_th)

                            # Badge label
                            tag_txt = f"{'ALERT' if is_v else 'FOCUS'}: {self.last_prob_v*100:.1f}%"
                            (tw, th), _ = cv2.getTextSize(tag_txt, cv2.FONT_HERSHEY_SIMPLEX, 0.45, 1)
                            badge_y1 = max(0, y - th - 8)
                            badge_y2 = y
                            cv2.rectangle(disp_frame, (x, badge_y1), (x + tw + 10, badge_y2), box_col, -1)
                            cv2.putText(
                                disp_frame, tag_txt, (x + 5, badge_y2 - 4),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA
                            )
            except Exception:
                pass

        hud_text = f"{'VIOLENCE' if is_v else 'SAFE'}: {self.last_prob_v*100:.1f}% ({self.last_latency_ms:.0f}ms)"
        cv2.putText(disp_frame, hud_text, (16, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.75, status_col, 2)

        resized = cv2.resize(disp_frame, (scaled_w, scaled_h), interpolation=cv2.INTER_AREA)
        rgb_disp = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
        pil_img = Image.fromarray(rgb_disp)
        
        letterbox = Image.new("RGB", (canvas_w, canvas_h), color="#000000")
        letterbox.paste(pil_img, (pad_x, pad_y))

        photo = ImageTk.PhotoImage(image=letterbox)
        self.canvas.create_image(0, 0, image=photo, anchor="nw")
        self.canvas.image = photo

        cur_sec = self.current_frame_idx / max(1.0, self.fps)
        tot_sec = self.total_frames / max(1.0, self.fps)
        self.time_lbl.config(text=f"{int(cur_sec//60):02d}:{int(cur_sec%60):02d} / {int(tot_sec//60):02d}:{int(tot_sec%60):02d}")
        self.frame_num_lbl.config(text=f"Frame: {self.current_frame_idx} / {self.total_frames}")

    def browse_model(self):
        f = filedialog.askopenfilename(
            title="Select Model Checkpoint (.pt / .onnx)",
            filetypes=[("Model Files", "*.pt *.onnx"), ("All files", "*.*")],
            initialdir=SCRIPT_DIR
        )
        if f and os.path.exists(f):
            if f.endswith(".pt"):
                self.engine = PyTorchInferenceEngine(f, self.weights_dir)
                self.model_pt_path = f
            elif f.endswith(".onnx"):
                self.engine = ONNXInferenceEngine(f)
                self.model_onnx_path = f
            self.engine_lbl.config(text=f"• {self.engine.name}")
            self.last_cam_map = None

    def on_close(self):
        self.is_running = False
        self.stop_video()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description="Children Observer Violence Detector Studio")
    parser.add_argument("--engine", type=str, default="pytorch", choices=["pytorch", "onnx"], help="Default inference engine")
    args = parser.parse_args()

    root = tk.Tk()
    app = ViolenceDetectorGUI(root, prefer_engine=args.engine)
    root.mainloop()


if __name__ == "__main__":
    main()

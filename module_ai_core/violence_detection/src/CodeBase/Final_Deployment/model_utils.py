# model_utils.py
"""
Model utilities for Violence Detection based on VD-MIL (MoViNet-A0 + Deep MIL Classifier).
Supports PyTorch MoViNet stream backbone and trained MIL classifier (model_20.pt).
"""
import os
import sys
from collections import OrderedDict
from typing import List, Optional, Union

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

# Ensure local movinets module is importable
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

try:
    from movinets import MoViNet
    from movinets.config import _C
except ImportError:
    try:
        from .movinets import MoViNet
        from .movinets.config import _C
    except ImportError:
        MoViNet = None
        _C = None

# Ensure unpickling legacy model_*.pt succeeds regardless of import path
if "movinet_classifier" not in sys.modules:
    import types
    mod = types.ModuleType("movinet_classifier")
    sys.modules["movinet_classifier"] = mod



class Net(nn.Module):
    """
    Multiple Instance Learning (MIL) Binary Classifier Head.
    Takes 2048-dim MoViNet-A0 feature vectors and outputs violence probability.
    """
    def __init__(self):
        super(Net, self).__init__()
        self.linear_relu_stack = nn.Sequential(
            nn.Linear(2048, 1024),
            nn.ReLU(),
            nn.Linear(1024, 512),
            nn.ReLU(),
            nn.Linear(512, 1),
            nn.Sigmoid(),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.linear_relu_stack(x)

# Bind Net to module alias
sys.modules["movinet_classifier"].Net = Net



class MoViNetViolenceModel(nn.Module):
    """
    End-to-End unified PyTorch model combining MoViNet-A0 backbone and MIL classifier.
    Input: (B, 3, T, 172, 172) video clip tensor normalized in [0.0, 1.0].
    Output: (B, 1) violence probability score in [0.0, 1.0].
    """
    def __init__(self, backbone: nn.Module, classifier: nn.Module):
        super().__init__()
        self.backbone = backbone
        self.classifier = classifier

    def clean_activation_buffers(self) -> None:
        if hasattr(self.backbone, "clean_activation_buffers"):
            self.backbone.clean_activation_buffers()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x: (B, 3, T, H, W) where H=172, W=172
        xf = self.backbone(x)
        norm_xf = F.normalize(xf, dim=1, p=2)
        score = self.classifier(norm_xf)
        return score


class MovinetClassifier:
    """
    Video clip batch classifier engine using MoViNet feature extractor and MIL classifier(s).
    Compatible with VD-MIL evaluation pipelines and real-time streaming.
    """
    def __init__(
        self,
        path_movinet_model: Optional[str] = None,
        detector_models: Optional[List[str]] = None,
        device: str = "cpu"
    ):
        self.device = torch.device(device if (device == "cpu" or torch.cuda.is_available()) else "cpu")

        # Resolve paths
        if path_movinet_model is None or not os.path.exists(path_movinet_model):
            default_weights_dir = os.path.join(SCRIPT_DIR, "movinet_weights")
            if os.path.exists(default_weights_dir):
                path_movinet_model = default_weights_dir

        if detector_models is None:
            default_model = os.path.join(SCRIPT_DIR, "model_20.pt")
            detector_models = [default_model] if os.path.exists(default_model) else []

        # 1. MoViNet Backbone
        if MoViNet is None or _C is None:
            raise ImportError("Could not import MoViNet from movinets module.")

        self.model_movinet = MoViNet(
            _C.MODEL.MoViNetA0,
            causal=True,
            pretrained=True,
            model_dir=path_movinet_model
        )
        self.model_movinet.classifier[3] = nn.Identity()
        self.model_movinet.to(self.device)
        self.model_movinet.eval()

        # 2. Classifier Head(s)
        self.classifier: List[nn.Module] = []
        for model_file in detector_models:
            if not os.path.exists(model_file):
                raise FileNotFoundError(f"Detector checkpoint not found at: {model_file}")

            # Safe load for both full module and state_dict checkpoints
            obj = torch.load(model_file, map_location=self.device, weights_only=False)
            if isinstance(obj, nn.Module):
                net_model = obj
            elif isinstance(obj, dict):
                net_model = Net()
                state_dict = obj.get("model", obj.get("state_dict", obj))
                cleaned_state = OrderedDict()
                for k, v in state_dict.items():
                    k_clean = k.replace("module.", "").replace("linear_relu_stack.", "")
                    if not k_clean.startswith("linear_relu_stack.") and k.startswith("linear_relu_stack."):
                        cleaned_state[k] = v
                    else:
                        cleaned_state[k] = v
                try:
                    net_model.load_state_dict(cleaned_state, strict=False)
                except Exception:
                    net_model.load_state_dict(obj, strict=False)
            else:
                raise TypeError(f"Unrecognized checkpoint type: {type(obj)}")

            net_model.to(self.device)
            net_model.eval()
            self.classifier.append(net_model)

    def clean_activation_buffers(self) -> None:
        if hasattr(self.model_movinet, "clean_activation_buffers"):
            self.model_movinet.clean_activation_buffers()

    @torch.no_grad()
    def __call__(self, list_clips: List[List[np.ndarray]]) -> np.ndarray:
        """
        Process a list of video clips where each clip is a list of T frames (BGR format, arbitrary size).
        Frames are resized to 172x172, converted to RGB, normalized in [0.0, 1.0], and evaluated.

        :param list_clips: [[img_0, img_1, ...img_T-1], ...]
        :return: (N, C) numpy array of scores (violence probabilities)
        """
        list_tensor_clips = []
        for clip in list_clips:
            # Resize to 172x172 and convert BGR -> RGB
            clip_rsz = [cv2.resize(img, (172, 172), interpolation=cv2.INTER_AREA) for img in clip]
            clip_rgb = [cv2.cvtColor(img, cv2.COLOR_BGR2RGB) for img in clip_rsz]
            list_tensor = [torch.from_numpy(img).unsqueeze(0) for img in clip_rgb]

            # (T, 172, 172, 3) -> (3, T, 172, 172)
            tensor_clip = torch.cat(list_tensor, dim=0).to(self.device)
            tensor_clip = tensor_clip.permute(3, 0, 1, 2).unsqueeze(0).float() / 255.0
            list_tensor_clips.append(tensor_clip)

        batch = torch.cat(list_tensor_clips, dim=0)

        self.clean_activation_buffers()
        xf = self.model_movinet(batch)
        norm_xf = F.normalize(xf, dim=1, p=2)

        scores_nxc = []
        for net in self.classifier:
            y = net(norm_xf)
            scores_nxc.append(y.cpu().numpy())

        return np.concatenate(scores_nxc, axis=1)


def load_movinet_classifier(
    movinet_weights_dir: Optional[str] = None,
    classifier_path: Optional[str] = None,
    device: str = "cpu"
) -> MoViNetViolenceModel:
    """
    Constructs and returns a unified MoViNetViolenceModel for PyTorch inference and ONNX export.
    """
    dev = torch.device(device if (device == "cpu" or torch.cuda.is_available()) else "cpu")

    if movinet_weights_dir is None or not os.path.exists(movinet_weights_dir):
        candidate_dirs = [
            os.path.join(SCRIPT_DIR, "movinet_weights"),
            os.path.join(SCRIPT_DIR, "..", "..", "Final_Deployment", "movinet_weights"),
        ]
        for cdir in candidate_dirs:
            if os.path.exists(cdir):
                movinet_weights_dir = cdir
                break

    if classifier_path is None or not os.path.exists(classifier_path):
        candidate_models = [
            os.path.join(SCRIPT_DIR, "model_20.pt"),
            os.path.join(SCRIPT_DIR, "model.pt"),
            os.path.join(SCRIPT_DIR, "model.pth"),
        ]
        for cpath in candidate_models:
            if os.path.exists(cpath):
                classifier_path = cpath
                break

    if MoViNet is None or _C is None:
        raise ImportError("Could not import MoViNet architecture.")

    backbone = MoViNet(
        _C.MODEL.MoViNetA0,
        causal=True,
        pretrained=True,
        model_dir=movinet_weights_dir
    )
    backbone.classifier[3] = nn.Identity()
    backbone.to(dev)
    backbone.eval()

    if classifier_path and os.path.exists(classifier_path):
        obj = torch.load(classifier_path, map_location=dev, weights_only=False)
        if isinstance(obj, nn.Module):
            net = obj
        elif isinstance(obj, dict):
            net = Net()
            state = obj.get("model", obj.get("state_dict", obj))
            net.load_state_dict(state, strict=False)
        else:
            net = Net()
    else:
        net = Net()

    net.to(dev)
    net.eval()

    full_model = MoViNetViolenceModel(backbone, net)
    full_model.to(dev)
    full_model.eval()
    return full_model


def load_model(model: Optional[nn.Module], model_path: str, device: Union[str, torch.device]):
    """
    Backwards-compatible load function.
    """
    dev = torch.device(device)
    if os.path.exists(model_path):
        state_dict = torch.load(model_path, map_location=dev, weights_only=False)
        if isinstance(state_dict, dict) and "model" in state_dict:
            state_dict = state_dict["model"]
        if isinstance(state_dict, nn.Module):
            model = state_dict
            model.to(dev)
            return model
        if model is not None and isinstance(state_dict, dict):
            new_state_dict = OrderedDict()
            for k, v in state_dict.items():
                key = k.replace("module.", "").replace("backbone.", "")
                new_state_dict[key] = v
            model.load_state_dict(new_state_dict, strict=False)
            model.to(dev)
            return model
    return model



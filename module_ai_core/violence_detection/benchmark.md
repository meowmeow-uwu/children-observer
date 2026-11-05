# Báo Cáo Kết Quả Đánh Giá & Benchmark Mô Hình Phát Hiện Bạo Lực (VD-MIL MoViNet-A0)

Sau khi **loại bỏ hoàn toàn các video nhiễu thuộc nhóm Weaponized** (vũ khí/súng/dao gây nhiễu cho môi trường giám sát trẻ em), hệ thống nhận diện bạo lực sử dụng kiến trúc **VD-MIL (MoViNet-A0 Backbone + Multiple Instance Learning Classifier)** đã được đánh giá lại toàn diện trên tập dữ liệu SCVD.

---

## 1. Cấu Trúc Dataset Sau Khi Làm Sạch

Tập dữ liệu SCVD sau khi loại bỏ nhóm **Weaponized** tập trung vào phân loại 2 hành vi chuẩn:
- **NonViolence (Bình thường / An toàn)**: Các hoạt động sinh hoạt, đi lại, chơi đùa bình thường.
- **Violence (Bạo lực thể chất / Ẩu đả)**: Hành vi đánh, đấm, đá, xô xát giữa người với người.

### Thống kê số lượng mẫu:
| Phân loại tập dữ liệu | NonViolence (Normal) | Violence | Tổng cộng |
|---|---|---|---|
| **Toàn bộ Dataset (Archive)** | 1,287 video | 1,199 video | **2,486 video** |
| **Tập Test (Sec Split)** | 169 video | 118 video | **287 video** |
| **Tập Test (Full Clip Converted)** | 46 video | 12 video | **58 video** |

- **Tiền xử lý**: Trích xuất 8 frames/clip, resize về `172 × 172`, chuẩn hóa RGB `[0.0, 1.0]`.
- **Mô hình**: MoViNet-A0 Causal + MIL Head (`model_20.pt`).

---

## 2. Kết Quả Đánh Giá Trên Tập Kiểm Thử (Test Set - Sec Split)

Tại ngưỡng quyết định tiêu chuẩn (**Threshold = 0.50**):

| Chỉ số (Metric) | Toàn Bộ Test Set | Lớp NonViolence | Lớp Violence |
|---|---|---|---|
| **Độ chính xác (Accuracy)** | **85.02%** | — | — |
| **Độ chính xác dự đoán (Precision)** | — | **80.29%** | **97.47%** |
| **Độ bao phủ / Nhạy (Recall)** | — | **98.82%** | **65.25%** |
| **F1-Score** | **0.8338 (Macro)** | **0.8859** | **0.7817** |
| **Số lượng mẫu (Support)** | 287 video | 169 video | 118 video |

### Ma trận nhầm lẫn (Confusion Matrix - Test Set):
```
                       DỰ ĐOÁN (PREDICTED)
                    NonViolence       Violence
THỰC TẾ NonViolence   167 (TN)          2 (FP)
(TRUE)  Violence       41 (FN)         77 (TP)
```
- **False Positives (Báo động giả)**: Chỉ **2 / 169** video an toàn bị báo nhầm (tỷ lệ FP chỉ **1.18%**, độ chính xác khi dự đoán Violence đạt cực cao **97.47%**).
- **True Positives (Phát hiện đúng)**: 77 / 118 video bạo lực được phát hiện chính xác.

---

## 3. Kết Quả Đánh Giá Trên Toàn Bộ Dữ Liệu (Full Dataset: 2,486 Video)

Tại ngưỡng tiêu chuẩn (**Threshold = 0.50**):

| Chỉ số (Metric) | Toàn Bộ Dataset | Lớp NonViolence | Lớp Violence |
|---|---|---|---|
| **Độ chính xác (Accuracy)** | **78.92%** | — | — |
| **Precision** | — | **75.15%** | **84.83%** |
| **Recall** | — | **88.58%** | **68.56%** |
| **Macro F1-Score** | **0.7857** | **0.8131** | **0.7583** |
| **Tổng số video** | 2,486 video | 1,287 video | 1,199 video |

### Ma trận nhầm lẫn (Confusion Matrix - Full Dataset):
```
                       DỰ ĐOÁN (PREDICTED)
                    NonViolence       Violence
THỰC TẾ NonViolence  1,140 (TN)        147 (FP)
(TRUE)  Violence       377 (FN)        822 (TP)
```

---

## 4. Khảo Sát Độ Nhạy Theo Ngưỡng Quyết Định (Threshold Sensitivity)

### A. Trên Toàn Bộ Dataset (2,486 Video):
| Threshold | Accuracy | Macro F1 | Prec (Violence) | Recall (Violence) | Prec (NonViolence) | Recall (NonViolence) |
|---|---|---|---|---|---|---|
| **0.30** | **79.49%** | **0.7921** | 84.48% | 70.39% | 76.13% | 87.96% |
| **0.40** | 79.24% | 0.7893 | 84.67% | 69.56% | 75.68% | 88.27% |
| **0.50 (Default)** | 78.92% | 0.7857 | 84.83% | 68.56% | 75.15% | 88.58% |
| **0.60** | 78.60% | 0.7821 | 84.99% | 67.56% | 74.62% | 88.89% |
| **0.70** | 78.36% | 0.7791 | 85.42% | 66.47% | 74.11% | 89.43% |

### B. Trên Tập Test Set (287 Video):
| Threshold | Accuracy | Macro F1 | Prec (Violence) | Recall (Violence) | Prec (NonViolence) | Recall (NonViolence) |
|---|---|---|---|---|---|---|
| **0.30** | 85.02% | 0.8354 | 95.18% | 66.95% | 80.88% | 97.63% |
| **0.40 (Tối ưu)** | **85.37%** | **0.8389** | **96.34%** | **66.95%** | **80.98%** | **98.22%** |
| **0.50 (Default)** | 85.02% | 0.8338 | 97.47% | 65.25% | 80.29% | 98.82% |
| **0.60** | 84.67% | 0.8296 | 97.44% | 64.41% | 79.90% | 98.82% |
| **0.70** | 84.32% | 0.8252 | 97.40% | 63.56% | 79.52% | 98.82% |

---

## 5. Tốc Độ & Hiệu Năng Tính Toán (Latency Benchmark)

| Phần cứng kiểm thử | Batch Size | Tốc độ suy luận | Độ trễ trung bình / video |
|---|---|---|---|
| **CPU (15 threads)** | 32 | **11.70 video/giây** | **~85.4 ms** |
| **CPU (Single clip batch 1)** | 1 | **~18.6 fps** | **~53.7 ms** |

---

## 6. Files Kết Quả Chi Tiết
- Full evaluation log JSON: `violence_detection/src/CodeBase/Final_Deployment/full_evaluation_results.json`
- Test split evaluation log JSON: `violence_detection/src/CodeBase/Final_Deployment/test_sec_split_results.json`
- Script thực thi: `violence_detection/src/CodeBase/Final_Deployment/evaluate_all.py`

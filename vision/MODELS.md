# 本機模型

預設模型目錄是專案的 `.local/models`。可用 `FT_MODEL_DIR` 設定。模型由檔案與 Python 依賴載入。部署時請另外保管這批已驗證的檔案及授權資料。

| 檔案 | 用途 |
| --- | --- |
| `yolov8n.pt` | 單機與門店使用的 YOLOv8n 人體偵測 |
| `age_deploy.prototxt`、`age_net.caffemodel` | 本機年齡區間估計 |
| `gender_deploy.prototxt`、`gender_net.caffemodel` | 本機性別估計 |
| `emotion_model.hdf5` | 本機 FER 表情估計，見 [模型來源](EMOTION_MODEL_NOTICE.md) |

128 維人臉擷取需在視覺 Python 環境安裝 `face-recognition`、`dlib` 及其 `face-recognition-models`。預設 CPU 可用。原本單機的 `FACE_APP_YOLO_MODEL`、門店的 `OPS_YOLO_MODEL` 及共用 `FT_YOLO_MODEL` 也可覆寫權重檔。共用的 ByteTrack 設定在 `vision/bytetrack-local.yaml`。

本機 AI 月報另使用文字模型服務及其權重，詳見[多門店部署](../docs/MULTISTORE.md)。

## 交付權重的 SHA-256

~~~text
e5e443b19e5ca4b6dd213f7a0bfbf03cde25e649708a2fccb65b843966da0c13  age_deploy.prototxt
6dde5d07df5ca1d66ff39e525693f05ccfb9d2c437e188fdd1a10d42e57fabd6  age_net.caffemodel
59534287fdfb125e30a94400296c25ea9f5d706fca93dd8adbbbed916799ea0e  emotion_model.hdf5
91f2ec19a1fbca8ede5d4b9ef6e60be85b3a976aaf5b50fa9a96d3e4b61a90a2  gender_deploy.prototxt
ac7571b281ae078817764b645a20541bd6aa1babeac20a45e6d8de7d61ba0e50  gender_net.caffemodel
f59b3d833e2ff32e194b5bb8e08d211dc7c5bdf144b90d2c8412c47ccfc83b36  yolov8n.pt
~~~

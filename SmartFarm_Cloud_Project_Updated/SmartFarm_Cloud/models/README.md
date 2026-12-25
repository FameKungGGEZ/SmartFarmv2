# Health model integration

The Edge Impulse archive previously supplied (`GreenOak_inferencing` Arduino library)
contains a C++/Arduino inference library, not a ready-to-load Python ONNX/TFLite model.
It also carries Edge Impulse subscription/license conditions. This project does not
copy or redistribute that SDK.

Current behavior:
1. A basic green-pixel screen labels a crop `NO_PLANT / CHECK CROP` when it has very
   little green content.
2. If green content is present, an HSV color heuristic returns a provisional label
   `Healthy (heuristic)` or `UnHealthy (heuristic)`.

This is NOT the trained Edge Impulse model and should not be treated as a reliable
plant-health diagnosis. To use the trained model on the cloud, export a server-compatible
ONNX or TensorFlow Lite model from your Edge Impulse project (subject to your plan's
license), place it here as `green_oak_health.onnx` or `.tflite`, then implement and test
its preprocessing, input normalization, and output-label order in `app/analysis.py`.
The known impulse input size is 96x96 and its two labels are Healthy / UnHealthy, but
that alone is not enough to infer the exact server preprocessing safely.

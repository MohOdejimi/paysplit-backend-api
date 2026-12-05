"""Writes sandbox selfie + liveness JPEGs to kyc-samples/ for POST /kyc/liveness/upload in Swagger."""

import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from smileid_spike import placeholder_face  # noqa: E402

out = Path(__file__).parent.parent / "kyc-samples"
out.mkdir(exist_ok=True)
(out / "selfie.jpg").write_bytes(placeholder_face())
frames = [placeholder_face(i) for i in range(1, 7)]
for i, frame in enumerate(frames, 1):
    (out / f"liveness_{i}.jpg").write_bytes(frame)
(out / "liveness.json").write_text(json.dumps({
    "selfie_image": base64.b64encode(placeholder_face()).decode(),
    "liveness_images": [base64.b64encode(f).decode() for f in frames],
}))
print(f"Wrote selfie.jpg, liveness_1..6.jpg and liveness.json to {out}")

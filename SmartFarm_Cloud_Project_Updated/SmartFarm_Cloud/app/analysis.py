"""Server-side crop screening and health analysis.

IMPORTANT: The current Edge Impulse Arduino archive is not a server Python model.
This module therefore uses a transparent HSV heuristic until a compatible ONNX
model is exported and configured. Never interpret heuristic output as a clinical
or guaranteed plant-health diagnosis.
"""
from __future__ import annotations
import os
from pathlib import Path
import cv2
import numpy as np


def crop_from_region(image: np.ndarray, region: dict) -> np.ndarray:
    h, w = image.shape[:2]
    x1 = max(0, min(w - 1, round(float(region['x']) * w)))
    y1 = max(0, min(h - 1, round(float(region['y']) * h)))
    x2 = max(x1 + 1, min(w, round((float(region['x']) + float(region['w'])) * w)))
    y2 = max(y1 + 1, min(h, round((float(region['y']) + float(region['h'])) * h)))
    return image[y1:y2, x1:x2].copy()


def analyze_crop(crop: np.ndarray) -> dict:
    if crop is None or crop.size == 0:
        return {"status": "IMAGE_UNCLEAR", "label": "Image unclear", "method": "screening"}

    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    # Broad vegetation-green screening. This is a simple visual heuristic,
    # not a trained Green Oak detector.
    green = ((hsv[:, :, 0] >= 25) & (hsv[:, :, 0] <= 100) &
             (hsv[:, :, 1] >= 35) & (hsv[:, :, 2] >= 25))
    green_ratio = float(np.count_nonzero(green)) / float(green.size)

    if green_ratio < 0.035:
        return {"status": "NO_PLANT", "label": "NO PLANT / CHECK CROP", "green_percent": round(green_ratio * 100, 2), "method": "green-pixel-screening"}

    # Color proportions are only a rough status indicator; they are not the
    # user's trained Healthy/UnHealthy Edge Impulse model.
    h, s, v = cv2.split(hsv)
    yellow = ((h >= 15) & (h < 35) & (s >= 35) & (v >= 70))
    brown = ((h >= 5) & (h < 25) & (s >= 35) & (v < 150))
    denom = max(1, int(np.count_nonzero(green | yellow | brown)))
    yellow_pct = 100.0 * int(np.count_nonzero(yellow)) / denom
    brown_pct = 100.0 * int(np.count_nonzero(brown)) / denom
    # Conservative threshold, clearly marked as heuristic.
    label = "UnHealthy (heuristic)" if (yellow_pct + brown_pct) >= 35 else "Healthy (heuristic)"
    return {
        "status": "PLANT_CANDIDATE", "label": label,
        "green_percent": round(green_ratio * 100, 2),
        "yellow_percent": round(yellow_pct, 2),
        "brown_percent": round(brown_pct, 2),
        "method": "HSV heuristic - NOT trained AI"
    }

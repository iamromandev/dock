"""Face box and 68 landmarks without mmpose: YuNet (opencv_zoo) finds the face, 2D-FAN (face-alignment) gives the same
68-point iBUG layout MuseTalk reads from DWPose (keypoints 23:91), and `musetalk_bbox` is MuseTalk's own crop logic
(`get_landmark_and_bbox` in musetalk/utils/preprocessing.py) applied to those points."""

import numpy as np

COORD_PLACEHOLDER = (0.0, 0.0, 0.0, 0.0)  # MuseTalk's marker for "no usable face in this frame"


def musetalk_bbox(land: np.ndarray, det_box, bbox_shift: int = 0):
    """MuseTalk's crop: x from the landmark extremes, bottom at the chin, top mirrored around the nose point
    (landmark 29) so the box is as tall above it as below it. Falls back to the detector box when degenerate."""
    land = land.astype(np.int32)
    half_y = int(land[29][1]) + bbox_shift
    half_dist = int(np.max(land[:, 1])) - half_y
    upper = max(0, half_y - half_dist)
    x1, y1, x2, y2 = int(np.min(land[:, 0])), int(upper), int(np.max(land[:, 0])), int(np.max(land[:, 1]))
    if y2 - y1 <= 0 or x2 - x1 <= 0 or x1 < 0:
        return tuple(int(v) for v in det_box[:4])
    return (x1, y1, x2, y2)


class FaceTracker:
    """YuNet detector + 2D-FAN landmarks on the CPU."""

    def __init__(self, yunet_path: str, fan_path: str):
        import face_alignment
        import face_alignment.api as fa_api
        import torch

        fa_api.load_file_from_url = lambda *a, **k: fan_path  # ty: ignore[invalid-assignment]  # weights come from our pinned local copy
        self.fa = face_alignment.FaceAlignment(
            face_alignment.LandmarksType.TWO_D,
            flip_input=False,
            device="cpu",
            face_detector="yunet",
            face_detector_kwargs={"path_to_detector": yunet_path},
            compile=False,
        )
        self.torch = torch

    def track(self, rgb: np.ndarray, bbox_shift: int = 0):
        """(bbox, 68x2 landmarks) of the largest face, or (COORD_PLACEHOLDER, None)."""
        boxes = self.fa.face_detector.detect_from_image(rgb.copy())
        if not boxes:
            return COORD_PLACEHOLDER, None
        box = max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
        with self.torch.no_grad():
            lms = self.fa.get_landmarks_from_image(rgb, detected_faces=[box[:4]])
        if not lms:
            return COORD_PLACEHOLDER, None
        return musetalk_bbox(lms[0], box, bbox_shift), lms[0]

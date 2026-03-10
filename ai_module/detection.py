import os
import logging
import cv2
import numpy as np
import tensorflow as tf
from ultralytics import YOLO

from django.conf import settings
from django.utils import timezone
from django.core.files.base import ContentFile
from django.db import transaction

from main.models import DetectionEvent, CameraDevice, Animal
from main.utils import (
    trigger_alerts_for_event,
    find_nearest_office,
    calculate_risk_level,
    apply_village_proximity_risk_escalation,
)

logger = logging.getLogger(__name__)

# -------------------------------------------------
# MODEL CONFIGURATION
# -------------------------------------------------
YOLO_MODEL_NAME = getattr(settings, "YOLO_MODEL_NAME", "yolov8n.pt")
YOLO_INFER_IMGSZ = int(getattr(settings, "YOLO_INFER_IMGSZ", 224))
YOLO_CONF_THRESHOLD = float(getattr(settings, "YOLO_CONF_THRESHOLD", 0.30))
YOLO_MIN_CONFIDENCE_PERCENT = float(getattr(settings, "YOLO_MIN_CONFIDENCE_PERCENT", 35))
CLASSIFIER_CONFIDENCE_THRESHOLD = float(getattr(settings, "CLASSIFIER_CONFIDENCE_THRESHOLD", 60))
BIG_CAT_OVERRIDE_CONFIDENCE_PERCENT = float(getattr(settings, "BIG_CAT_OVERRIDE_CONFIDENCE_PERCENT", 25))
BIG_CAT_FALLBACK_CONFIDENCE_PERCENT = float(
    getattr(settings, "BIG_CAT_FALLBACK_CONFIDENCE_PERCENT", 12)
)
DETECTION_BACKEND = getattr(settings, "DETECTION_BACKEND", "hybrid").strip().lower()
DANGEROUS_ALERT_MIN_CONFIDENCE_PERCENT = float(
    getattr(settings, "DANGEROUS_ALERT_MIN_CONFIDENCE_PERCENT", 45)
)
DETECTION_TOP_K = int(getattr(settings, "DETECTION_TOP_K", 5))

yolo_model = None
classifier_model = None


def _get_yolo_model():
    global yolo_model
    if yolo_model is None:
        yolo_model = YOLO(YOLO_MODEL_NAME)
    return yolo_model


def _get_classifier_model():
    global classifier_model
    if classifier_model is None:
        classifier_model = tf.keras.applications.MobileNetV2(weights="imagenet")
    return classifier_model

COCO_ANIMAL_NAMES = {
    "bird", "cat", "dog", "horse", "sheep",
    "cow", "elephant", "bear", "zebra", "giraffe",
}
EXCLUDED_ANIMAL_LABELS = {"cat", "dog"}
ANIMAL_KEYWORDS = {
    "animal", "bird", "cat", "dog", "horse", "sheep", "cow",
    "elephant", "bear", "zebra", "giraffe", "deer", "monkey",
    "tiger", "lion", "leopard", "fox", "wolf", "boar", "bison",
}
GENERIC_PET_CLASSES = {"cat", "dog"}
BIG_CAT_HINTS = {
    "lion", "tiger", "leopard", "cheetah", "jaguar",
    "snow leopard", "cougar", "panther",
}


def _normalize(text):
    # Normalize model labels like "wild_boar" / "wild-boar" -> "wild boar"
    return " ".join(
        (text or "")
        .strip()
        .lower()
        .replace("_", " ")
        .replace("-", " ")
        .split()
    )


def _is_label_match(left, right):
    a = _normalize(left)
    b = _normalize(right)
    return bool(a and b and (a == b or a in b or b in a))


def _is_animal_text(label):
    text = _normalize(label)
    return any(token in text for token in ANIMAL_KEYWORDS)


def _is_excluded_label(label):
    normalized = _normalize(label)
    return any(
        normalized == blocked or blocked in normalized
        for blocked in EXCLUDED_ANIMAL_LABELS
    )


def _prepare_classifier_input(img_input):
    if isinstance(img_input, np.ndarray):
        img = tf.image.resize(img_input, (224, 224)).numpy()
        x = np.expand_dims(img, axis=0)
        x = tf.keras.applications.mobilenet_v2.preprocess_input(x)
        return x

    img_path = str(img_input)
    if not os.path.exists(img_path):
        img_path = os.path.join(settings.MEDIA_ROOT, img_path)
    if not os.path.exists(img_path):
        return None

    img = tf.keras.utils.load_img(img_path, target_size=(224, 224))
    x = tf.keras.utils.img_to_array(img)
    x = np.expand_dims(x, axis=0)
    x = tf.keras.applications.mobilenet_v2.preprocess_input(x)
    return x


def _to_ndarray(img_input):
    if isinstance(img_input, np.ndarray):
        return img_input
    img_path = str(img_input)
    if not os.path.exists(img_path):
        img_path = os.path.join(settings.MEDIA_ROOT, img_path)
    if not os.path.exists(img_path):
        return None
    return cv2.imread(img_path)


def _extract_crop_from_box(img_input, box):
    frame = _to_ndarray(img_input)
    if frame is None or not box:
        return None
    h, w = frame.shape[:2]
    x = max(0, int(box.get("x", 0)))
    y = max(0, int(box.get("y", 0)))
    bw = max(1, int(box.get("w", 0)))
    bh = max(1, int(box.get("h", 0)))
    x2 = min(w, x + bw)
    y2 = min(h, y + bh)
    if x2 <= x or y2 <= y:
        return None
    return frame[y:y2, x:x2]


def _predict_with_yolo(img_input):
    model = _get_yolo_model()
    configured_animals = {
        _normalize(name)
        for name in Animal.objects.values_list("name", flat=True)
    }
    results = model(
        img_input,
        conf=YOLO_CONF_THRESHOLD,
        imgsz=YOLO_INFER_IMGSZ,
        verbose=False,
    )

    best_label = None
    best_conf = 0.0
    best_box = None

    for result in results:
        for box in result.boxes:
            conf = float(box.conf[0])
            cls_id = int(box.cls[0])
            label = str(model.names[cls_id])
            normalized = _normalize(label)

            is_known_animal = normalized in COCO_ANIMAL_NAMES
            is_configured_animal = any(_is_label_match(normalized, a) for a in configured_animals)
            if not (is_known_animal or is_configured_animal):
                continue
            if _is_excluded_label(normalized):
                continue

            if conf > best_conf:
                x1, y1, x2, y2 = box.xyxy[0].tolist()
                best_conf = conf
                best_label = label
                best_box = {
                    "x": int(x1),
                    "y": int(y1),
                    "w": int(x2 - x1),
                    "h": int(y2 - y1),
                }

    if not best_label:
        return None, 0.0, None
    return best_label, round(best_conf * 100, 2), best_box


def _predict_classifier_candidates(img_input, top_k=5):
    x = _prepare_classifier_input(img_input)
    if x is None:
        return []

    preds = _get_classifier_model().predict(x, verbose=0)
    decoded = tf.keras.applications.mobilenet_v2.decode_predictions(preds, top=top_k)[0]
    candidates = []
    for item in decoded:
        label = item[1].replace("_", " ")
        conf = round(float(item[2]) * 100, 2)
        if _is_animal_text(label) and not _is_excluded_label(label):
            candidates.append((label, conf))
    return candidates


def _predict_with_classifier(img_input):
    candidates = _predict_classifier_candidates(img_input, top_k=5)
    if not candidates:
        return None, 0.0

    return candidates[0][0], candidates[0][1]


def _get_configured_species():
    return [name.strip() for name in Animal.objects.values_list("name", flat=True) if name and name.strip()]


def _map_to_configured_species(label, configured_species):
    """
    Maps model label to canonical species name from master data.
    """
    if not label:
        return label
    normalized_label = _normalize(label)
    for species in configured_species:
        if _is_label_match(normalized_label, species):
            return species
    return label


def _is_dangerous(label):
    dangerous_names = Animal.objects.filter(is_dangerous=True).values_list("name", flat=True)
    return any(_is_label_match(label, dangerous) for dangerous in dangerous_names)


def _encode_image_content(img_input, filename_prefix="capture"):
    if isinstance(img_input, np.ndarray):
        ok, buffer = cv2.imencode(".jpg", img_input)
        if not ok:
            return None
        return ContentFile(
            buffer.tobytes(),
            name=f"{filename_prefix}_{timezone.now().strftime('%Y%m%d_%H%M%S')}.jpg",
        )

    img_path = str(img_input)
    if not os.path.exists(img_path):
        img_path = os.path.join(settings.MEDIA_ROOT, img_path)
    if not os.path.exists(img_path):
        return None
    with open(img_path, "rb") as f:
        return ContentFile(f.read(), name=os.path.basename(img_path))


def save_detection_event(camera, img_input, inference, latitude=None, longitude=None, source="system"):
    label = inference.get("label")
    if not label or _normalize(label) == "no animal":
        return None, False

    confidence = float(inference.get("confidence", 0))
    risk_level = inference.get("risk_level", "LOW")
    alert = bool(inference.get("alert"))
    distance_to_village = inference.get("distance_to_village_km")
    nearest_office = inference.get("_nearest_office")
    if nearest_office is None and latitude is not None and longitude is not None:
        nearest_office = find_nearest_office(latitude, longitude)

    image_content = _encode_image_content(img_input, filename_prefix=source or "capture")

    with transaction.atomic():
        event = DetectionEvent.objects.create(
            camera=camera,
            image=image_content,
            label=str(label).title(),
            confidence=confidence,
            risk_level=risk_level,
            latitude=latitude,
            longitude=longitude,
            distance_to_village=distance_to_village,
            office=nearest_office,
            is_action_taken=alert,
            action_notes=inference.get("action_notes", f"Detection source: {source}"),
        )

        if alert:
            trigger_alerts_for_event(event, camera)

    return event, False


def predict_animal(img_input, latitude=None, longitude=None, create_event=True, camera=None, source="manual_upload"):
    try:
        configured_species = _get_configured_species()

        label = None
        confidence = 0.0
        box = None
        used_yolo = False
        classifier_candidates = []

        if DETECTION_BACKEND in {"hybrid", "yolo"}:
            label, confidence, box = _predict_with_yolo(img_input)
            used_yolo = bool(label)

        if DETECTION_BACKEND in {"hybrid", "classifier"}:
            # In hybrid mode, refine species using classifier on detected crop first.
            if used_yolo and box:
                crop = _extract_crop_from_box(img_input, box)
                if crop is not None:
                    classifier_candidates = _predict_classifier_candidates(crop, top_k=DETECTION_TOP_K)
            if not classifier_candidates:
                classifier_candidates = _predict_classifier_candidates(img_input, top_k=DETECTION_TOP_K)

            if not used_yolo:
                if classifier_candidates:
                    label, confidence = classifier_candidates[0][0], classifier_candidates[0][1]
            else:
                # COCO YOLO maps lion/tiger-like objects to generic classes.
                normalized_yolo = _normalize(label)
                best_big_cat_candidate = None
                for candidate_label, candidate_conf in classifier_candidates:
                    normalized_candidate = _normalize(candidate_label)
                    if any(hint in normalized_candidate for hint in BIG_CAT_HINTS):
                        if (
                            best_big_cat_candidate is None
                            or candidate_conf > best_big_cat_candidate[1]
                        ):
                            best_big_cat_candidate = (candidate_label, candidate_conf)

                if best_big_cat_candidate:
                    min_big_cat_conf = (
                        BIG_CAT_OVERRIDE_CONFIDENCE_PERCENT
                        if normalized_yolo in GENERIC_PET_CLASSES
                        else BIG_CAT_FALLBACK_CONFIDENCE_PERCENT
                    )
                    if best_big_cat_candidate[1] >= min_big_cat_conf:
                        label = best_big_cat_candidate[0]
                        confidence = max(confidence, best_big_cat_candidate[1])

        if not label:
            return {
                "label": "No Animal",
                "confidence": 0,
                "alert": False,
                "risk_level": "LOW",
                "distance_to_village_km": None,
                "office_assigned": None,
                "box": None,
                "top_candidates": [],
            }

        if _is_excluded_label(label):
            return {
                "label": "No Animal",
                "confidence": round(confidence, 2),
                "alert": False,
                "risk_level": "LOW",
                "distance_to_village_km": None,
                "office_assigned": None,
                "box": None,
                "top_candidates": [],
            }

        # Canonicalize model label against configured master species.
        label = _map_to_configured_species(label, configured_species)

        min_conf = YOLO_MIN_CONFIDENCE_PERCENT if used_yolo else CLASSIFIER_CONFIDENCE_THRESHOLD
        if confidence < min_conf:
            return {
                "label": "No Animal",
                "confidence": round(confidence, 2),
                "alert": False,
                "risk_level": "LOW",
                "distance_to_village_km": None,
                "office_assigned": None,
                "box": box,
                "top_candidates": classifier_candidates,
            }

        risk_level = calculate_risk_level(label, timezone.now())
        nearest_office = None
        distance_to_village = None

        if latitude is not None and longitude is not None:
            risk_level, distance_to_village = apply_village_proximity_risk_escalation(
                risk_level, latitude, longitude
            )
            nearest_office = find_nearest_office(latitude, longitude)

        # If a dangerous species is detected and passes model confidence gates above,
        # escalate immediately for field safety.
        is_dangerous_species = _is_dangerous(label)
        dangerous = is_dangerous_species
        if is_dangerous_species and confidence < DANGEROUS_ALERT_MIN_CONFIDENCE_PERCENT:
            logger.info(
                "Dangerous species '%s' detected below alert confidence gate (%.2f < %.2f). "
                "Escalating due to dangerous master classification.",
                label,
                confidence,
                DANGEROUS_ALERT_MIN_CONFIDENCE_PERCENT,
            )
        if dangerous and risk_level == "LOW":
            risk_level = "HIGH"

        inference = {
            "label": str(label).title(),
            "confidence": round(confidence, 2),
            "alert": dangerous,
            "risk_level": risk_level,
            "distance_to_village_km": round(distance_to_village, 2) if distance_to_village is not None else None,
            "office_assigned": nearest_office.name if nearest_office else None,
            "_nearest_office": nearest_office,
            "box": box,
            "action_notes": f"Computed risk: {risk_level}",
            "event_id": None,
            "top_candidates": classifier_candidates,
        }

        if create_event:
            if camera is None:
                camera, _ = CameraDevice.objects.get_or_create(
                    device_id=source,
                    defaults={"location_name": source.replace("_", " ").title()},
                )
            event, _ = save_detection_event(
                camera=camera,
                img_input=img_input,
                inference=inference,
                latitude=latitude,
                longitude=longitude,
                source=source,
            )
            if event:
                inference["event_id"] = event.id

        # Remove internal object before API response
        inference.pop("_nearest_office", None)
        return inference

    except Exception as exc:
        logger.exception("Prediction engine failure")
        return {
            "label": f"Error: {exc}",
            "confidence": 0,
            "alert": False,
            "risk_level": "UNKNOWN",
            "distance_to_village_km": None,
            "office_assigned": None,
            "box": None,
            "top_candidates": [],
        }

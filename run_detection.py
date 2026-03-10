import os
import cv2
import time
import signal
import threading
import logging
from collections import Counter, deque

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone


def _setting(name, default):
    try:
        return getattr(settings, name, default)
    except ImproperlyConfigured:
        return default


CONFIDENCE_THRESHOLD = float(_setting("YOLO_MIN_CONFIDENCE_PERCENT", 35))
ALERT_COOLDOWN_SECONDS = int(_setting("RUNNER_ALERT_COOLDOWN_SECONDS", 60))
EVENT_COOLDOWN_SECONDS = int(_setting("RUNNER_EVENT_COOLDOWN_SECONDS", 10))
FRAME_SKIP = int(_setting("RUNNER_FRAME_SKIP", 3))
RECONNECT_DELAY = int(_setting("RUNNER_RECONNECT_DELAY", 5))
CONSENSUS_WINDOW_SIZE = int(_setting("RUNNER_CONSENSUS_WINDOW_SIZE", 5))
CONSENSUS_MIN_COUNT = int(_setting("RUNNER_CONSENSUS_MIN_COUNT", 3))


class ConsensusWindow:
    """Run-detection style consensus gate for noisy per-frame predictions."""

    def __init__(self, window_size=CONSENSUS_WINDOW_SIZE, min_count=CONSENSUS_MIN_COUNT):
        self.window_size = int(window_size)
        self.min_count = int(min_count)
        self.label_window = deque(maxlen=self.window_size)
        self.result_window = deque(maxlen=self.window_size)

    def push(self, result):
        label = str(result.get("label", "")).strip()
        if not label:
            return None

        self.label_window.append(label)
        self.result_window.append(result)

        counts = Counter(self.label_window)
        consensus_label, consensus_count = counts.most_common(1)[0]
        if consensus_count < self.min_count:
            return None

        consensus_results = [
            item for item in self.result_window
            if str(item.get("label", "")) == consensus_label
        ]
        if not consensus_results:
            return None

        avg_conf = sum(float(item.get("confidence", 0)) for item in consensus_results) / len(consensus_results)
        accepted = dict(consensus_results[-1])
        accepted["label"] = consensus_label
        accepted["confidence"] = round(avg_conf, 2)
        return accepted


running = True


def stop_signal_handler(sig, frame):
    global running
    logging.info("Stopping detection system...")
    running = False


def monitor_camera(camera, predict_animal, save_detection_event):
    global running

    logging.info("Monitoring camera: %s", camera.location_name)

    last_alert_time = None
    last_event_time = None
    frame_count = 0
    consensus = ConsensusWindow()

    while running:
        try:
            if not camera.feed_url:
                logging.warning("No feed URL for %s", camera.location_name)
                return

            source = int(camera.feed_url) if camera.feed_url.isdigit() else camera.feed_url
            cap = cv2.VideoCapture(source)

            if not cap.isOpened():
                logging.warning("Cannot open %s. Retrying...", camera.location_name)
                time.sleep(RECONNECT_DELAY)
                continue

            logging.info("Connected to %s", camera.location_name)

            while running and cap.isOpened():
                ret, frame = cap.read()
                if not ret:
                    logging.warning("Lost feed from %s", camera.location_name)
                    break

                frame_count += 1
                if frame_count % FRAME_SKIP != 0:
                    continue

                result = predict_animal(
                    frame,
                    latitude=camera.latitude,
                    longitude=camera.longitude,
                    create_event=False,
                    source=camera.device_id or "runner",
                )

                label = str(result.get("label", "")).strip()
                confidence = float(result.get("confidence", 0))
                if confidence < CONFIDENCE_THRESHOLD:
                    continue
                if not label or label.lower() in {"no animal", "image not found"}:
                    continue

                accepted = consensus.push(result)
                if not accepted:
                    continue

                now = timezone.now()
                alert_needed = bool(accepted.get("alert", False))
                can_save_event = not last_event_time or (now - last_event_time).seconds >= EVENT_COOLDOWN_SECONDS
                can_alert = not last_alert_time or (now - last_alert_time).seconds >= ALERT_COOLDOWN_SECONDS
                if not (can_save_event or (alert_needed and can_alert)):
                    continue

                event, _ = save_detection_event(
                    camera=camera,
                    img_input=frame,
                    inference=accepted,
                    latitude=camera.latitude,
                    longitude=camera.longitude,
                    source=camera.device_id or "runner",
                )

                if event:
                    last_event_time = now
                    if alert_needed:
                        last_alert_time = now

            cap.release()
            time.sleep(RECONNECT_DELAY)

        except Exception as exc:
            logging.error("Camera error (%s): %s", camera.location_name, exc)
            time.sleep(RECONNECT_DELAY)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "main.settings")
    import django
    django.setup()

    from main.models import CameraDevice
    from ai_module.detection import predict_animal, save_detection_event

    signal.signal(signal.SIGINT, stop_signal_handler)

    logging.info("Starting AI Detection System...")
    cameras = CameraDevice.objects.filter(is_active=True)
    if not cameras.exists():
        logging.warning("No active cameras found.")
        return

    threads = []
    for camera in cameras:
        thread = threading.Thread(
            target=monitor_camera,
            args=(camera, predict_animal, save_detection_event),
            daemon=True,
        )
        thread.start()
        threads.append(thread)

    while running:
        time.sleep(1)

    logging.info("Stopping all camera threads...")
    for thread in threads:
        thread.join()
    logging.info("System stopped.")


if __name__ == "__main__":
    main()

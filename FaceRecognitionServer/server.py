import cv2
import numpy as np
import face_recognition
import threading
import os
import time
import urllib.request
from flask import Flask, Response
import requests

app = Flask(__name__)

latest_frame = None
display_frame = None
recognized_name = "Skeniranje..."
is_analyzing = False
frame_lock = threading.Lock()

# --- IP adrese ---
ESP32_URL = "http://192.168.4.1:81/stream"
ESP32_IP  = "http://192.168.4.1"

# KONTROLA LED DIODA
def control_led(color):
    try:
        requests.get(f"{ESP32_IP}/led?color={color}", timeout=3)
        def turn_off():
            time.sleep(3)
            try:
                requests.get(f"{ESP32_IP}/led?color=off", timeout=3)
            except:
                pass
        threading.Thread(target=turn_off, daemon=True).start()
    except:
        pass

# UČITAVANJE POZNATIH LICA

known_face_encodings = []
known_face_names = []

if not os.path.exists("known_faces"):
    os.makedirs("known_faces")
    print("Kreiran je folder 'known_faces'. Ubaci slike lica unutra pa ponovo pokreni!")

print("Učitavam poznata lica...")
for filename in os.listdir("known_faces"):
    if filename.endswith((".jpg", ".png", ".jpeg")):
        img_path = os.path.join("known_faces", filename)
        img = face_recognition.load_image_file(img_path)
        enc = face_recognition.face_encodings(img)
        if enc:
            known_face_encodings.append(enc[0])
            known_face_names.append(os.path.splitext(filename)[0])
            print(f"  OK: {os.path.splitext(filename)[0]}")
        else:
            print(f"  GRESKA: Nije pronađeno lice u: {filename}")

print(f"Ukupno učitano: {len(known_face_names)} lica")

# POZADINSKA ANALIZA LICA
def analyze_face():
    global recognized_name, is_analyzing

    last_result = "Skeniranje..."
    stable_count = 0
    NEEDED = 3
    last_known_person = None
    last_known_time = 0
    HOLD_SECONDS = 5
    last_led_color = None 
    while True:
        with frame_lock:
            frame = latest_frame.copy() if latest_frame is not None else None

        if frame is None or is_analyzing:
            time.sleep(0.1)
            continue

        is_analyzing = True

        try:
            small_frame = cv2.resize(frame, (0, 0), fx=0.25, fy=0.25)
            rgb_frame = cv2.cvtColor(small_frame, cv2.COLOR_BGR2RGB)
            face_locations = face_recognition.face_locations(rgb_frame, model="small", number_of_times_to_upsample=1)

            if face_locations:
                face_encodings = face_recognition.face_encodings(rgb_frame, face_locations)
                names = []
                for face_encoding in face_encodings:
                    name = "Nepoznata osoba"
                    if known_face_encodings:
                        matches = face_recognition.compare_faces(known_face_encodings, face_encoding, tolerance=0.6)
                        distances = face_recognition.face_distance(known_face_encodings, face_encoding)
                        best = int(np.argmin(distances))
                        if matches[best]:
                            name = known_face_names[best]
                    names.append(name)
                current_result = " | ".join(names)
            else:
                current_result = "Nema lica"

            # Stabilizacija rezultata
            if current_result == last_result:
                stable_count += 1
            else:
                stable_count = 1
                last_result = current_result

            if stable_count >= NEEDED:
                if current_result not in ("Nema lica", "Nepoznata osoba", "Skeniranje..."):
                    if last_led_color != "green":  # pozovi samo ako se promijenilo
                        control_led("green")
                        last_led_color = "green"
                    recognized_name = current_result
                    last_known_person = current_result
                    last_known_time = time.time()
                elif current_result == "Nepoznata osoba":
                    if last_led_color != "red":
                        control_led("red")
                        last_led_color = "red"
                    recognized_name = current_result
                elif last_known_person and (time.time() - last_known_time < HOLD_SECONDS):
                    recognized_name = last_known_person
                else:
                    if last_led_color != "off":
                        control_led("off")
                        last_led_color = "off"
                    recognized_name = current_result
        except Exception as e:
            print(f"Greška u analizi: {e}")
        finally:
            is_analyzing = False

        time.sleep(0.5)

# PRIJEM VIDEO STREAMA SA ESP32
def receive_video_stream():
    global latest_frame, display_frame

    print(f"Povezujem se na: {ESP32_URL}")

    while True:
        try:
            req = urllib.request.Request(ESP32_URL, headers={"Connection": "keep-alive"})
            stream = urllib.request.urlopen(req, timeout=30)
            bytes_buffer = b''
            last_frame_time = time.time()
            print("Uspjesno povezan na stream!")

            while True:
                if time.time() - last_frame_time > 15:
                    print("Stream zamrznut. Reconnect...")
                    break

                chunk = stream.read(4096)
                if not chunk:
                    break

                bytes_buffer += chunk

                start = bytes_buffer.find(b'\xff\xd8')
                end = bytes_buffer.find(b'\xff\xd9')

                if start != -1 and end != -1 and end > start:
                    jpg = bytes_buffer[start:end + 2]
                    bytes_buffer = bytes_buffer[end + 2:]

                    frame = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
                    if frame is None:
                        continue

                    last_frame_time = time.time()

                    with frame_lock:
                        latest_frame = frame.copy()

                    # Boja teksta prema statusu
                    if recognized_name in ("Nema lica", "Skeniranje..."):
                        color = (0, 255, 255)   # Žuta
                    elif recognized_name == "Nepoznata osoba":
                        color = (0, 0, 255)     # Crvena
                    else:
                        color = (0, 255, 0)     # Zelena

                    display = frame.copy()
                    cv2.rectangle(display, (5, 5), (420, 50), (0, 0, 0), -1)
                    cv2.putText(display, f"Identitet: {recognized_name}", (10, 32),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.75, color, 2)
                    display_frame = display

        except Exception as e:
            print(f"Greška: {e}. Reconnect za 3 sekunde...")

        time.sleep(3)

# FLASK WEB SERVER
def gen_frames():
    while True:
        if display_frame is not None:
            ret, buffer = cv2.imencode('.jpg', display_frame)
            if ret:
                yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + buffer.tobytes() + b'\r\n')
        time.sleep(0.033)

@app.route('/video_feed')
def video_feed():
    return Response(gen_frames(), mimetype='multipart/x-mixed-replace; boundary=frame')

@app.route('/')
def index():
    return f'''
    <!DOCTYPE html>
    <html>
    <head>
        <title>Smart Gate</title>
        <meta charset="UTF-8">
        <style>
            body {{ background: #111; color: white; text-align: center; font-family: sans-serif; padding: 20px; }}
            h2 {{ color: #00ff88; }}
            img {{ width: 70%; max-width: 800px; border: 2px solid #333; border-radius: 8px; }}
            .info {{ margin-top: 10px; color: #888; font-size: 0.85em; }}
        </style>
    </head>
    <body>
        <h2>Smart Gate — Face Recognition</h2>
        <img src="/video_feed">
        <div class="info">
            Poznate osobe u bazi: {len(known_face_names)} &nbsp;|&nbsp;
            {", ".join(known_face_names) if known_face_names else "Nema učitanih lica!"}
        </div>
    </body>
    </html>
    '''

# POKRETANJE
if __name__ == "__main__":
    threading.Thread(target=receive_video_stream, daemon=True).start()
    threading.Thread(target=analyze_face, daemon=True).start()
    print("Otvori browser na: http://localhost:5000")
    app.run(host='0.0.0.0', port=5000, threaded=True)
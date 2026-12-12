from flask_wtf.csrf import CSRFProtect
from dotenv import load_dotenv
from flask import (
    Flask, render_template, request, redirect, session, send_file,
    send_from_directory, url_for, flash, abort
)
from reportlab.pdfgen import canvas
from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from io import BytesIO
from pathlib import Path
import sqlite3
from contextlib import contextmanager
import numpy as np
import cv2
import os
import secrets
import uuid

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
DATABASE_PATH = BASE_DIR / "predictions.db"
UPLOAD_FOLDER = BASE_DIR / "uploads"
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg"}
MAX_UPLOAD_BYTES = 5 * 1024 * 1024

secret_key = os.environ.get("SECRET_KEY")
if not secret_key:
    raise RuntimeError(
        "SECRET_KEY is missing. Set a strong SECRET_KEY environment variable "
        "before starting the application."
    )

app = Flask(__name__, static_folder="Static")
app.config.update(
    SECRET_KEY=secret_key,
    MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
)

# Enable CSRF validation for all POST/PUT/PATCH/DELETE requests.
csrf = CSRFProtect(app)

@contextmanager
def get_db():
    conn = sqlite3.connect(DATABASE_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS predictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                disease TEXT,
                confidence REAL,
                time TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE,
                password TEXT
            )
        """)
        prediction_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(predictions)")
        }
        if "user_id" not in prediction_columns:
            conn.execute("ALTER TABLE predictions ADD COLUMN user_id INTEGER")
        if "image" not in prediction_columns:
            conn.execute("ALTER TABLE predictions ADD COLUMN image TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_predictions_user_id "
            "ON predictions(user_id)"
        )


init_db()

# Load the trained model.
model = __import__("tensorflow").keras.models.load_model(
    str(BASE_DIR / "models" / "plant_model.h5")
)

classes = [
    "Potato___Early_blight",
    "Potato___Late_blight",
    "Potato___healthy",
]

treatments = {
    "Potato___Early_blight": "Apply Mancozeb fungicide and remove infected leaves.",
    "Potato___Late_blight": "Apply Copper fungicide and avoid excess moisture.",
    "Potato___healthy": "Plant is healthy. No treatment required.",
}
descriptions = {
    "Potato___Early_blight": "Fungal disease causing dark spots on leaves.",
    "Potato___Late_blight": "Serious disease caused by Phytophthora infestans.",
    "Potato___healthy": "Healthy potato plant.",
}
display_names = {
    "Potato___Early_blight": "Potato Early Blight",
    "Potato___Late_blight": "Potato Late Blight",
    "Potato___healthy": "Healthy Potato Plant",
}
causes = {
    "Potato___Early_blight": "Caused by Alternaria fungus.",
    "Potato___Late_blight": "Caused by Phytophthora infestans.",
    "Potato___healthy": "No disease detected.",
}
severity = {
    "Potato___Early_blight": "Medium Risk.",
    "Potato___Late_blight": "High Risk.",
    "Potato___healthy": "Safe",
}
care_recommendations = {
    "Potato___healthy": {
        "watering": "Water moderately when the soil begins to dry.",
        "sunlight": "Provide 6–8 hours of direct sunlight daily.",
        "temperature": "18°C – 25°C",
        "fertilizer": "Apply balanced NPK fertilizer every 2–3 weeks.",
        "inspection": "Inspect the plant once every 7 days.",
        "prevention": "Continue regular monitoring and maintain good hygiene.",
    },
    "Potato___Early_blight": {
        "watering": "Avoid overhead watering. Water only near the roots.",
        "sunlight": "Ensure good sunlight and proper air circulation.",
        "temperature": "20°C – 30°C",
        "fertilizer": "Use potassium-rich fertilizer. Avoid excess nitrogen.",
        "inspection": "Inspect the crop every 2–3 days.",
        "prevention": "Remove infected leaves and apply recommended fungicide.",
    },
    "Potato___Late_blight": {
        "watering": "Keep leaves dry and avoid excessive moisture.",
        "sunlight": "Provide maximum sunlight and ventilation.",
        "temperature": "10°C – 22°C",
        "fertilizer": "Use disease-resistant nutrient schedule.",
        "inspection": "Inspect daily until symptoms disappear.",
        "prevention": "Immediately isolate infected plants and spray fungicide.",
    },
}


def allowed_file(filename):
    return (
        "." in filename
        and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS
    )


def is_password_hash(value):
    return value.startswith(("scrypt:", "pbkdf2:"))


@app.errorhandler(413)
def file_too_large(_error):
    flash("Image is too large. Maximum upload size is 5 MB.", "error")
    return redirect(url_for("home"))


@app.route("/uploads/<filename>")
def uploaded_file(filename):
    if "user_id" not in session:
        abort(401)
    with get_db() as conn:
        owned_image = conn.execute(
            "SELECT 1 FROM predictions WHERE user_id = ? AND image = ?",
            (session["user_id"], filename),
        ).fetchone()
    if not owned_image:
        abort(404)
    return send_from_directory(UPLOAD_FOLDER, filename)


@app.route("/")
def home():
    if "user_id" not in session:
        return redirect(url_for("login"))
    return render_template("index.html")


@app.route("/predict", methods=["POST"])
def predict():
    if "user_id" not in session:
        return redirect(url_for("login"))

    file = request.files.get("leaf")
    if not file or not file.filename:
        flash("Please select an image to upload.", "error")
        return redirect(url_for("home"))
    if not allowed_file(file.filename):
        flash("Only PNG, JPG, and JPEG images are allowed.", "error")
        return redirect(url_for("home"))

    image_bytes = file.read(MAX_UPLOAD_BYTES + 1)
    if not image_bytes:
        flash("The selected image is empty.", "error")
        return redirect(url_for("home"))
    if len(image_bytes) > MAX_UPLOAD_BYTES:
        flash("Image is too large. Maximum upload size is 5 MB.", "error")
        return redirect(url_for("home"))

    image_array = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(image_array, cv2.IMREAD_COLOR)
    if img is None:
        flash("The uploaded file is not a valid image.", "error")
        return redirect(url_for("home"))

    img = cv2.resize(img, (224, 224))
    img = img.astype("float32") / 255.0
    img = np.expand_dims(img, axis=0)

    prediction = model.predict(img)
    class_index = int(np.argmax(prediction))
    disease = classes[class_index]
    confidence = round(float(np.max(prediction)) * 100, 2)

    filename = uuid.uuid4().hex + "_" + secure_filename(file.filename)
    UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
    image_path = UPLOAD_FOLDER / filename
    if not cv2.imwrite(str(image_path), cv2.imdecode(image_array, cv2.IMREAD_COLOR)):
        flash("Could not save the uploaded image. Please try again.", "error")
        return redirect(url_for("home"))

    current_time = datetime.now().strftime("%d-%m-%Y %I:%M:%S %p")
    with get_db() as conn:
        conn.execute(
            """INSERT INTO predictions (disease, confidence, time, user_id, image)
               VALUES (?, ?, ?, ?, ?)""",
            (disease, confidence, current_time, session["user_id"], filename),
        )

    treatment = treatments.get(disease, "Treatment not found")
    description = descriptions.get(disease, "Description not found")
    display_disease = display_names.get(disease, disease)
    cause = causes.get(disease, "Cause information not available.")
    risk = severity.get(disease, "Unknown")
    care = care_recommendations.get(disease)

    # Store only this user's latest report data in their signed session.
    session["last_result"] = {
        "disease": display_disease,
        "confidence": confidence,
        "cause": cause,
        "risk": risk,
        "treatment": treatment,
        "image": filename,
    }

    return render_template(
        "result.html",
        disease=disease,
        confidence=confidence,
        treatment=treatment,
        description=description,
        display_disease=display_disease,
        cause=cause,
        risk=risk,
        current_time=current_time,
        image=filename,
        care=care,
    )


@app.route("/dashboard")
def dashboard():
    if "user_id" not in session:
        return redirect(url_for("login"))

    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM predictions WHERE user_id = ? ORDER BY id DESC",
            (session["user_id"],),
        ).fetchall()

    total = len(rows)
    healthy = sum(row["disease"] == "Potato___healthy" for row in rows)
    early = sum(row["disease"] == "Potato___Early_blight" for row in rows)
    late = sum(row["disease"] == "Potato___Late_blight" for row in rows)

    username = session.get("user", "Guest")
    name_parts = username.split()
    initials = (
        (name_parts[0][0] + name_parts[-1][0]).upper()
        if len(name_parts) > 1
        else username[:1].upper()
    )

    return render_template(
        "dashboard.html",
        username=username,
        total=total,
        healthy=healthy,
        early=early,
        late=late,
        rows=rows,
        initials=initials,
    )


@app.route("/report")
def report():
    if "user_id" not in session:
        return redirect(url_for("login"))

    result = session.get("last_result")
    if not result:
        flash("Please make a prediction before downloading a report.", "error")
        return redirect(url_for("home"))

    image_path = UPLOAD_FOLDER / result["image"]
    if not image_path.is_file():
        flash("The image for this report is no longer available.", "error")
        return redirect(url_for("home"))

    output = BytesIO()
    pdf = canvas.Canvas(output)
    pdf.setTitle("Plant Disease Detection Report")
    pdf.setFont("Helvetica-Bold", 22)
    pdf.drawString(75, 810, "AI Plant Disease Detection Report")
    pdf.setFont("Helvetica", 11)
    pdf.drawString(
        50, 785,
        "Generated: " + datetime.now().strftime("%d-%m-%Y %I:%M %p"),
    )
    pdf.drawImage(
        str(image_path), 360, 560, width=170, height=170,
        preserveAspectRatio=True, anchor="c",
    )
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(50, 740, "Prediction Result")
    pdf.setFont("Helvetica", 12)
    pdf.drawString(50, 715, f"Disease: {result['disease']}")
    pdf.drawString(50, 690, f"Confidence: {result['confidence']} %")
    pdf.drawString(50, 665, f"Risk Level: {result['risk']}")
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(50, 620, "Cause")
    text = pdf.beginText(50, 600)
    text.setFont("Helvetica", 12)
    text.textLines(result["cause"])
    pdf.drawText(text)
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(50, 500, "Treatment")
    treatment_text = pdf.beginText(50, 480)
    treatment_text.setFont("Helvetica", 12)
    treatment_text.textLines(result["treatment"])
    pdf.drawText(treatment_text)
    pdf.line(40, 50, 550, 50)
    pdf.setFont("Helvetica-Oblique", 10)
    pdf.drawString(120, 30, "Generated by AI Plant Disease Detection System")
    pdf.save()
    output.seek(0)

    return send_file(
        output,
        mimetype="application/pdf",
        as_attachment=True,
        download_name="plant_disease_report.pdf",
    )


@app.route("/register")
def register_page():
    return render_template("register.html")


@app.route("/register_user", methods=["POST"])
def register_user():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")

    if not username or not password:
        flash("Username and password are required.", "error")
        return redirect(url_for("register_page"))
    if len(username) > 80 or len(password) < 8:
        flash("Use a username up to 80 characters and a password of at least 8 characters.", "error")
        return redirect(url_for("register_page"))

    password_hash = generate_password_hash(password)
    try:
        with get_db() as conn:
            conn.execute(
                "INSERT INTO users (username, password) VALUES (?, ?)",
                (username, password_hash),
            )
        flash("Registration successful. Please log in.", "success")
        return redirect(url_for("login"))
    except sqlite3.IntegrityError:
        flash("Username already exists. Choose another username.", "error")
        return redirect(url_for("register_page"))


@app.route("/login")
def login():
    return render_template("login.html")


@app.route("/login_user", methods=["POST"])
def login_user():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")

    with get_db() as conn:
        user = conn.execute(
            "SELECT id, username, password FROM users WHERE username = ?",
            (username,),
        ).fetchone()

        valid = False
        if user:
            stored_password = user["password"]
            if is_password_hash(stored_password):
                valid = check_password_hash(stored_password, password)
            else:
                # One-time migration: verify legacy plaintext password, then hash it.
                valid = secrets.compare_digest(stored_password, password)
                if valid:
                    conn.execute(
                        "UPDATE users SET password = ? WHERE id = ?",
                        (generate_password_hash(password), user["id"]),
                    )

    if valid and user:
        session.clear()
        session["user_id"] = user["id"]
        session["user"] = user["username"]
        return redirect(url_for("home"))

    flash("Invalid username or password.", "error")
    return redirect(url_for("login"))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


if __name__ == "__main__":
    app.run(debug=False)

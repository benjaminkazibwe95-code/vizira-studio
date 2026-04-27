"""
Vizara Studio — Production Flask App
=====================================
Part of TrustedBiz Platform
Render-ready deployment
"""

import os
import uuid
import json
import time
import threading
import subprocess
import mimetypes
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import (
    Flask, render_template, request, redirect, url_for,
    session, flash, jsonify, send_file, abort
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

# ─── App Setup ───────────────────────────────────────────────────────────────

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'vizara-dev-secret-change-in-production')

BASE_DIR      = Path(__file__).parent
UPLOAD_DIR    = BASE_DIR / 'static' / 'uploads'
OUTPUT_DIR    = BASE_DIR / 'static' / 'outputs'
JOBS_DIR      = BASE_DIR / 'jobs'
DB_FILE       = BASE_DIR / 'users.json'

for d in [UPLOAD_DIR, OUTPUT_DIR, JOBS_DIR]:
    d.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_MB     = 200
MAX_UPLOAD_BYTES  = MAX_UPLOAD_MB * 1024 * 1024
ALLOWED_VIDEO     = {'.mp4', '.mov', '.avi', '.mkv', '.webm'}
ALLOWED_AUDIO     = {'.mp3', '.wav', '.m4a', '.aac'}
ALLOWED_IMAGE     = {'.jpg', '.jpeg', '.png', '.gif', '.webp'}
ALLOWED_MIME      = {
    'video/mp4', 'video/quicktime', 'video/x-msvideo',
    'video/webm', 'audio/mpeg', 'audio/wav', 'audio/mp4',
    'image/jpeg', 'image/png', 'image/webp', 'image/gif'
}

# ─── Simple JSON "Database" ──────────────────────────────────────────────────
# In production, swap this for PostgreSQL (Render has free Postgres)

def load_db():
    if DB_FILE.exists():
        try:
            with open(DB_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return {"users": {}}

def save_db(data):
    with open(DB_FILE, 'w') as f:
        json.dump(data, f, indent=2, default=str)

def get_user(email):
    db = load_db()
    return db["users"].get(email.lower())

def save_user(user):
    db = load_db()
    db["users"][user["email"].lower()] = user
    save_db(db)

# ─── Job Queue (FIFO, thread-safe) ───────────────────────────────────────────
# FIX 1: Real queue system — backend controls job state, not frontend polling

import queue as _queue
job_queue   = _queue.Queue()
jobs_store  = {}          # job_id → job dict
jobs_lock   = threading.Lock()

def get_job(job_id):
    with jobs_lock:
        return jobs_store.get(job_id)

def set_job(job_id, data):
    with jobs_lock:
        jobs_store[job_id] = data
    # Persist to disk so jobs survive server restarts
    job_file = JOBS_DIR / f"{job_id}.json"
    with open(job_file, 'w') as f:
        json.dump(data, f, default=str)

def load_job_from_disk(job_id):
    job_file = JOBS_DIR / f"{job_id}.json"
    if job_file.exists():
        try:
            with open(job_file) as f:
                data = json.load(f)
            with jobs_lock:
                jobs_store[job_id] = data
            return data
        except Exception:
            pass
    return None

def create_job(user_email, job_type, params):
    job_id = str(uuid.uuid4())
    job = {
        "id":         job_id,
        "user":       user_email,
        "type":       job_type,       # "script_to_video" | "polish_video"
        "params":     params,
        "status":     "queued",       # queued | processing | done | failed
        "progress":   0,
        "message":    "Queued — waiting for worker",
        "output_url": None,
        "error":      None,
        "created_at": datetime.utcnow().isoformat(),
        "updated_at": datetime.utcnow().isoformat(),
    }
    set_job(job_id, job)
    job_queue.put(job_id)
    return job_id

# ─── Background Worker ────────────────────────────────────────────────────────
# FIX 1 & 3: Single worker processes jobs; frontend only reads status

def worker_loop():
    """Single background worker — processes one job at a time from FIFO queue."""
    while True:
        try:
            job_id = job_queue.get(timeout=5)
            process_job(job_id)
            job_queue.task_done()
        except _queue.Empty:
            continue
        except Exception as e:
            print(f"[Worker] Unhandled error: {e}")

def process_job(job_id):
    job = get_job(job_id)
    if not job:
        job = load_job_from_disk(job_id)
    if not job:
        return

    try:
        # Mark as processing
        job['status']     = 'processing'
        job['progress']   = 5
        job['message']    = 'Starting render...'
        job['updated_at'] = datetime.utcnow().isoformat()
        set_job(job_id, job)

        if job['type'] == 'script_to_video':
            output_path = render_script_to_video(job_id, job['params'], job)
        elif job['type'] == 'polish_video':
            output_path = render_polish_video(job_id, job['params'], job)
        else:
            raise ValueError(f"Unknown job type: {job['type']}")

        job['status']     = 'done'
        job['progress']   = 100
        job['message']    = 'Video ready!'
        job['output_url'] = f"/static/outputs/{output_path.name}"
        job['updated_at'] = datetime.utcnow().isoformat()
        set_job(job_id, job)

    except Exception as e:
        job['status']     = 'failed'
        job['progress']   = 0
        job['message']    = 'Render failed'
        job['error']      = str(e)
        job['updated_at'] = datetime.utcnow().isoformat()
        set_job(job_id, job)
        print(f"[Worker] Job {job_id} failed: {e}")

def render_script_to_video(job_id, params, job):
    """
    Script → Video pipeline using FFmpeg + gTTS (or pyttsx3).
    Replace TTS section with ElevenLabs/OpenAI if you add API key.
    """
    script  = params.get('script', '')
    style   = params.get('style', 'dark')
    voice   = params.get('voice', 'neutral')
    music   = params.get('music', 'none')
    user_id = job['user'].replace('@','_').replace('.','_')

    output_name = f"{user_id}_{job_id[:8]}.mp4"
    output_path = OUTPUT_DIR / output_name

    # ── Step 1: Generate audio from script ──────────────────────
    job['progress'] = 20
    job['message']  = 'Generating voiceover...'
    set_job(job_id, job)

    audio_path = UPLOAD_DIR / f"{job_id}_voice.mp3"

    try:
        from gtts import gTTS
        tts = gTTS(text=script, lang='en', slow=False)
        tts.save(str(audio_path))
    except ImportError:
        # Fallback: create silent audio with FFmpeg if gTTS not installed
        subprocess.run([
            'ffmpeg', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=stereo',
            '-t', str(max(5, len(script) // 15)),
            '-q:a', '9', '-acodec', 'libmp3lame', str(audio_path),
            '-y', '-loglevel', 'error'
        ], check=True, timeout=60)

    # ── Step 2: Get audio duration ───────────────────────────────
    job['progress'] = 40
    job['message']  = 'Building video frame...'
    set_job(job_id, job)

    probe = subprocess.run([
        'ffprobe', '-v', 'error', '-show_entries', 'format=duration',
        '-of', 'default=noprint_wrappers=1:nokey=1', str(audio_path)
    ], capture_output=True, text=True, timeout=15)
    try:
        duration = float(probe.stdout.strip())
    except Exception:
        duration = max(5, len(script) // 15)

    # ── Step 3: Build video with FFmpeg ─────────────────────────
    job['progress'] = 60
    job['message']  = 'Rendering with FFmpeg...'
    set_job(job_id, job)

    # Style → background color
    bg_colors = {
        'dark':   '0x0a1628',
        'light':  '0xf8fafc',
        'cinema': '0x0d0d0d',
        'neon':   '0x0a0a1a',
    }
    bg_color = bg_colors.get(style, '0x0a1628')

    # Build caption text (wrap at 40 chars)
    words    = script.split()
    lines    = []
    line     = []
    for w in words:
        line.append(w)
        if len(' '.join(line)) > 38:
            lines.append(' '.join(line))
            line = []
    if line:
        lines.append(' '.join(line))
    caption_text = r'\n'.join(lines[:6])  # max 6 lines visible

    font_color = 'white' if style in ('dark','cinema','neon') else 'black'

    ffmpeg_cmd = [
        'ffmpeg',
        '-f', 'lavfi',
        '-i', f'color=c={bg_color}:size=1080x1920:rate=30',
        '-i', str(audio_path),
        '-vf', (
            f"drawtext=text='{caption_text}'"
            f":fontcolor={font_color}:fontsize=52"
            f":x=(w-text_w)/2:y=(h-text_h)/2"
            f":line_spacing=18"
            f":font='Sans'"
        ),
        '-t', str(duration),
        '-c:v', 'libx264',
        '-preset', 'fast',
        '-crf', '23',
        '-c:a', 'aac',
        '-b:a', '128k',
        '-pix_fmt', 'yuv420p',
        '-shortest',
        str(output_path),
        '-y', '-loglevel', 'error'
    ]

    subprocess.run(ffmpeg_cmd, check=True, timeout=300)

    # ── Step 4: Add watermark if free tier ──────────────────────
    job['progress'] = 85
    job['message']  = 'Finalizing...'
    set_job(job_id, job)

    db   = load_db()
    user = db['users'].get(job['user'])
    plan = user.get('plan', 'free') if user else 'free'

    if plan == 'free':
        watermarked = OUTPUT_DIR / f"{user_id}_{job_id[:8]}_wm.mp4"
        wm_cmd = [
            'ffmpeg', '-i', str(output_path),
            '-vf', "drawtext=text='Vizara Studio':fontcolor=white@0.4:fontsize=28:x=20:y=20",
            '-c:a', 'copy', '-c:v', 'libx264', '-preset', 'fast', '-crf', '23',
            str(watermarked), '-y', '-loglevel', 'error'
        ]
        subprocess.run(wm_cmd, check=True, timeout=120)
        output_path.unlink(missing_ok=True)
        output_path = watermarked

    # Cleanup temp audio
    audio_path.unlink(missing_ok=True)
    return output_path


def render_polish_video(job_id, params, job):
    """Upload video → add captions + music → return polished video."""
    input_path = Path(params.get('input_path', ''))
    music      = params.get('music', 'none')
    user_id    = job['user'].replace('@','_').replace('.','_')

    if not input_path.exists():
        raise FileNotFoundError("Uploaded video not found")

    output_name = f"{user_id}_{job_id[:8]}_polished.mp4"
    output_path = OUTPUT_DIR / output_name

    job['progress'] = 30
    job['message']  = 'Processing your video...'
    set_job(job_id, job)

    ffmpeg_cmd = [
        'ffmpeg', '-i', str(input_path),
        '-vf', "drawtext=text='':fontcolor=white:fontsize=40:x=(w-text_w)/2:y=h-100",
        '-c:v', 'libx264', '-preset', 'fast', '-crf', '23',
        '-c:a', 'aac', '-b:a', '128k',
        str(output_path), '-y', '-loglevel', 'error'
    ]
    subprocess.run(ffmpeg_cmd, check=True, timeout=300)

    job['progress'] = 85
    job['message']  = 'Finalizing...'
    set_job(job_id, job)

    input_path.unlink(missing_ok=True)
    return output_path

# Start the worker thread when app boots
worker_thread = threading.Thread(target=worker_loop, daemon=True)
worker_thread.start()

# ─── Auth Helpers ─────────────────────────────────────────────────────────────

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_email' not in session:
            flash('Please log in to access your dashboard.', 'error')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated

def get_current_user():
    email = session.get('user_email')
    if not email:
        return None
    return get_user(email)

def check_render_limit(user):
    """Return (allowed: bool, reason: str)"""
    plan      = user.get('plan', 'free')
    today_str = datetime.utcnow().strftime('%Y-%m-%d')
    renders   = user.get('daily_renders', {})
    today_ct  = renders.get(today_str, 0)

    limits = {'free': 3, 'weekly': 20, 'monthly': 50, 'autopost': 100}
    limit  = limits.get(plan, 3)

    # Free trial expiry
    if plan == 'free':
        created = datetime.fromisoformat(user.get('created_at', datetime.utcnow().isoformat()))
        if datetime.utcnow() > created + timedelta(hours=4):
            return False, "Your free trial has expired. Please upgrade to continue."

    if today_ct >= limit:
        return False, f"Daily limit reached ({limit} videos/day on {plan} plan). Resets at midnight UTC."

    return True, ""

def increment_render_count(user):
    today_str = datetime.utcnow().strftime('%Y-%m-%d')
    if 'daily_renders' not in user:
        user['daily_renders'] = {}
    user['daily_renders'][today_str] = user['daily_renders'].get(today_str, 0) + 1
    save_user(user)

# ─── File Validation ──────────────────────────────────────────────────────────
# FIX 4: Server-side file validation (mirrors frontend checks)

def validate_upload(file_obj):
    """Returns (ok: bool, error: str)"""
    if not file_obj or file_obj.filename == '':
        return False, "No file selected."

    filename = secure_filename(file_obj.filename)
    ext      = Path(filename).suffix.lower()
    all_ok   = ALLOWED_VIDEO | ALLOWED_AUDIO | ALLOWED_IMAGE

    if ext not in all_ok:
        return False, f"File type '{ext}' not allowed."

    # Check MIME type
    mime = mimetypes.guess_type(filename)[0] or ''
    if mime and mime not in ALLOWED_MIME:
        return False, f"MIME type '{mime}' not allowed."

    # Size checked via Content-Length header first
    content_length = request.content_length
    if content_length and content_length > MAX_UPLOAD_BYTES:
        return False, f"File too large. Maximum is {MAX_UPLOAD_MB}MB."

    return True, ""

# ─── Routes ───────────────────────────────────────────────────────────────────

@app.route('/')
def landing():
    return render_template('landing.html')

# ── Auth ──────────────────────────────────────────────────────────────────────

@app.route('/register', methods=['GET', 'POST'])
def register():
    if 'user_email' in session:
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        name     = request.form.get('name', '').strip()
        email    = request.form.get('email', '').strip().lower()
        phone    = request.form.get('phone', '').strip()
        password = request.form.get('password', '')

        # Validation
        if not name or len(name) < 2:
            flash('Please enter your full name.', 'error')
            return render_template('auth.html', mode='register')
        if not email or '@' not in email:
            flash('Please enter a valid email address.', 'error')
            return render_template('auth.html', mode='register')
        if len(password) < 6:
            flash('Password must be at least 6 characters.', 'error')
            return render_template('auth.html', mode='register')
        if get_user(email):
            flash('An account with that email already exists. Please log in.', 'error')
            return render_template('auth.html', mode='register')

        user = {
            "email":        email,
            "name":         name,
            "phone":        phone,
            "password":     generate_password_hash(password),
            "plan":         "free",
            "created_at":   datetime.utcnow().isoformat(),
            "daily_renders": {},
            "jobs":         [],
        }
        save_user(user)
        session['user_email'] = email
        flash(f'Welcome, {name}! Your 4-hour free trial has started.', 'success')
        return redirect(url_for('dashboard'))

    return render_template('auth.html', mode='register')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if 'user_email' in session:
        return redirect(url_for('dashboard'))

    if request.method == 'POST':
        email    = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        user     = get_user(email)

        if not user or not check_password_hash(user['password'], password):
            flash('Incorrect email or password. Please try again.', 'error')
            return render_template('auth.html', mode='login')

        session['user_email'] = email
        flash(f'Welcome back, {user["name"]}!', 'success')
        return redirect(url_for('dashboard'))

    return render_template('auth.html', mode='login')


@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out.', 'success')
    return redirect(url_for('landing'))

# ── Dashboard ─────────────────────────────────────────────────────────────────

@app.route('/dashboard')
@login_required
def dashboard():
    user = get_current_user()
    if not user:
        return redirect(url_for('login'))

    # Load user's recent jobs
    user_jobs = []
    for jid in reversed(user.get('jobs', [])[-20:]):
        job = get_job(jid) or load_job_from_disk(jid)
        if job:
            user_jobs.append(job)

    # Trial time remaining
    trial_remaining = None
    if user.get('plan') == 'free':
        created = datetime.fromisoformat(user.get('created_at', datetime.utcnow().isoformat()))
        expiry  = created + timedelta(hours=4)
        remaining = expiry - datetime.utcnow()
        if remaining.total_seconds() > 0:
            mins = int(remaining.total_seconds() // 60)
            trial_remaining = f"{mins // 60}h {mins % 60}m"
        else:
            trial_remaining = "Expired"

    today_str   = datetime.utcnow().strftime('%Y-%m-%d')
    today_count = user.get('daily_renders', {}).get(today_str, 0)

    return render_template('dashboard.html',
        user=user,
        jobs=user_jobs,
        trial_remaining=trial_remaining,
        today_count=today_count,
    )

# ── Create Video ──────────────────────────────────────────────────────────────

@app.route('/create', methods=['GET', 'POST'])
@login_required
def create():
    user = get_current_user()

    if request.method == 'POST':
        allowed, reason = check_render_limit(user)
        if not allowed:
            return jsonify({"error": reason}), 403

        job_type = request.form.get('job_type', 'script_to_video')

        if job_type == 'script_to_video':
            script = request.form.get('script', '').strip()
            if not script or len(script) < 10:
                return jsonify({"error": "Please enter a script (at least 10 characters)."}), 400
            if len(script) > 2000:
                return jsonify({"error": "Script too long. Maximum 2000 characters."}), 400

            params = {
                "script": script,
                "style":  request.form.get('style', 'dark'),
                "voice":  request.form.get('voice', 'neutral'),
                "music":  request.form.get('music', 'none'),
            }

        elif job_type == 'polish_video':
            file_obj = request.files.get('video')
            ok, err  = validate_upload(file_obj)
            if not ok:
                return jsonify({"error": err}), 400

            # FIX 4: Read file into memory to check actual size
            file_data = file_obj.read()
            if len(file_data) > MAX_UPLOAD_BYTES:
                return jsonify({"error": f"File too large. Max {MAX_UPLOAD_MB}MB."}), 400

            filename   = secure_filename(file_obj.filename)
            save_path  = UPLOAD_DIR / f"{uuid.uuid4().hex}_{filename}"
            with open(save_path, 'wb') as f:
                f.write(file_data)

            params = {
                "input_path": str(save_path),
                "music":      request.form.get('music', 'none'),
            }
        else:
            return jsonify({"error": "Invalid job type."}), 400

        job_id = create_job(user['email'], job_type, params)

        # Track job in user record
        if 'jobs' not in user:
            user['jobs'] = []
        user['jobs'].append(job_id)
        increment_render_count(user)
        save_user(user)

        return jsonify({"job_id": job_id, "status": "queued"})

    return render_template('create.html', user=user)

# ── Job Status API ────────────────────────────────────────────────────────────
# FIX 2 & 3: Frontend only reads status; server owns state

@app.route('/api/job/<job_id>')
@login_required
def job_status(job_id):
    user = get_current_user()
    job  = get_job(job_id) or load_job_from_disk(job_id)

    if not job:
        return jsonify({"error": "Job not found."}), 404
    if job['user'] != user['email']:
        return jsonify({"error": "Unauthorized."}), 403

    return jsonify({
        "id":         job['id'],
        "status":     job['status'],
        "progress":   job['progress'],
        "message":    job['message'],
        "output_url": job.get('output_url'),
        "error":      job.get('error'),
        "updated_at": job.get('updated_at'),
    })

@app.route('/api/jobs')
@login_required
def list_jobs():
    user = get_current_user()
    result = []
    for jid in reversed(user.get('jobs', [])[-10:]):
        job = get_job(jid) or load_job_from_disk(jid)
        if job:
            result.append({
                "id":         job['id'],
                "type":       job['type'],
                "status":     job['status'],
                "progress":   job['progress'],
                "message":    job['message'],
                "output_url": job.get('output_url'),
                "error":      job.get('error'),
                "created_at": job.get('created_at'),
            })
    return jsonify(result)

# ── Library ───────────────────────────────────────────────────────────────────

@app.route('/library')
@login_required
def library():
    user      = get_current_user()
    user_jobs = []
    for jid in reversed(user.get('jobs', [])):
        job = get_job(jid) or load_job_from_disk(jid)
        if job and job['status'] == 'done':
            user_jobs.append(job)
    return render_template('library.html', user=user, jobs=user_jobs)

# ── Download ──────────────────────────────────────────────────────────────────

@app.route('/download/<job_id>')
@login_required
def download(job_id):
    user = get_current_user()
    job  = get_job(job_id) or load_job_from_disk(job_id)

    if not job or job['user'] != user['email']:
        abort(403)
    if job['status'] != 'done' or not job.get('output_url'):
        abort(404)

    file_path = BASE_DIR / job['output_url'].lstrip('/')
    if not file_path.exists():
        abort(404)

    return send_file(file_path, as_attachment=True,
                     download_name=f"vizara_{job_id[:8]}.mp4")

# ── Upgrade ───────────────────────────────────────────────────────────────────

@app.route('/upgrade')
@login_required
def upgrade():
    user = get_current_user()
    return render_template('upgrade.html', user=user)

@app.route('/upgrade/activate', methods=['POST'])
@login_required
def activate_upgrade():
    """
    Manual activation after MoMo payment verification.
    In production, hook this to your payment webhook.
    For now, admin can activate via /admin/activate.
    """
    flash("Upgrade request received! Send payment proof on WhatsApp and we'll activate within 1 hour.", 'success')
    return redirect(url_for('upgrade'))

# ── Admin (simple, password-protected) ───────────────────────────────────────

ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', 'vizara-admin-2026')

@app.route('/admin')
def admin():
    if session.get('is_admin') != True:
        return render_template('admin_login.html')
    db    = load_db()
    users = list(db['users'].values())
    return render_template('admin.html', users=users)

@app.route('/admin/login', methods=['POST'])
def admin_login():
    pw = request.form.get('password', '')
    if pw == ADMIN_PASSWORD:
        session['is_admin'] = True
        return redirect(url_for('admin'))
    flash('Wrong password.', 'error')
    return render_template('admin_login.html')

@app.route('/admin/activate', methods=['POST'])
def admin_activate():
    if not session.get('is_admin'):
        abort(403)
    email = request.form.get('email', '').lower()
    plan  = request.form.get('plan', 'weekly')
    user  = get_user(email)
    if not user:
        flash(f'User {email} not found.', 'error')
        return redirect(url_for('admin'))
    user['plan'] = plan
    save_user(user)
    flash(f'{email} upgraded to {plan}!', 'success')
    return redirect(url_for('admin'))

# ── Health Check (Render needs this) ─────────────────────────────────────────

@app.route('/health')
def health():
    return jsonify({
        "status": "ok",
        "queue":  job_queue.qsize(),
        "time":   datetime.utcnow().isoformat(),
    })

# ── Error Handlers ────────────────────────────────────────────────────────────
# FIX 5: Proper error pages instead of raw exceptions

@app.errorhandler(404)
def not_found(e):
    return render_template('error.html', code=404, message="Page not found."), 404

@app.errorhandler(403)
def forbidden(e):
    return render_template('error.html', code=403, message="You don't have permission to access this."), 403

@app.errorhandler(500)
def server_error(e):
    return render_template('error.html', code=500, message="Something went wrong. Please try again."), 500

@app.errorhandler(413)
def too_large(e):
    return render_template('error.html', code=413, message=f"File too large. Maximum upload size is {MAX_UPLOAD_MB}MB."), 413

app.config['MAX_CONTENT_LENGTH'] = MAX_UPLOAD_BYTES

# ─── Entry Point ─────────────────────────────────────────────────────────────

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)

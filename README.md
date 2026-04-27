# Vizara Studio — Full Platform

Part of **TrustedBiz**. AI video creation platform for Uganda.

---

## 📁 File Structure

```
vizara/
├── app.py                  ← Main Flask app (all routes + job system)
├── requirements.txt        ← Python dependencies
├── render.yaml             ← Render.com deployment config
├── users.json              ← Auto-created on first run (user database)
├── jobs/                   ← Auto-created (job state files)
├── static/
│   ├── uploads/            ← Temp uploaded files
│   └── outputs/            ← Rendered videos
└── templates/
    ├── landing.html        ← Public landing page
    ├── auth.html           ← Login + Register
    ├── dashboard.html      ← User dashboard
    ├── create.html         ← Create video page
    ├── library.html        ← My videos library
    ├── upgrade.html        ← Pricing + MoMo payment
    ├── admin_login.html    ← Admin login
    ├── admin.html          ← Admin panel (activate users)
    └── error.html          ← 404 / 500 error pages
```

---

## 🚀 Deploy on Render (Step by Step)

### Step 1 — Push to GitHub
1. Create a new GitHub repo (e.g. `vizara-studio`)
2. Upload ALL these files keeping the same folder structure
3. Make sure `app.py` is in the root

### Step 2 — Create Web Service on Render
1. Go to [render.com](https://render.com) → New → Web Service
2. Connect your GitHub repo
3. Settings:
   - **Runtime:** Python 3
   - **Build Command:** `pip install -r requirements.txt`
   - **Start Command:** `gunicorn app:app --workers 2 --bind 0.0.0.0:$PORT --timeout 300`

### Step 3 — Set Environment Variables on Render
In Render dashboard → Environment → Add these:
```
SECRET_KEY        = any-long-random-string-here
ADMIN_PASSWORD    = your-secret-admin-password
```

### Step 4 — Add Persistent Disk
Render free tier loses files on restart. Add a disk:
- Render dashboard → your service → Disks → Add Disk
- Mount path: `/opt/render/project/src`
- Size: 1GB (free)

### Step 5 — Deploy
Click **Deploy**. Takes 2-3 minutes. Your app will be live at:
`https://vizara-studio.onrender.com`

---

## ⚙️ After Deploy — First Things To Do

1. **Update your MoMo number** in `templates/upgrade.html`
   - Search for `256700000000` and replace with your real number

2. **Test registration** at `/register`

3. **Check admin panel** at `/admin`
   - Login with your `ADMIN_PASSWORD`
   - This is where you activate users after they pay

4. **Test a render** — create a script video to confirm FFmpeg works

---

## 💰 Activating Paid Users

When someone pays on MoMo:
1. Go to `/admin`
2. Find their email in the table
3. Select their plan (weekly / monthly / autopost)
4. Click **Activate**

Done — they get instant access.

---

## 🔧 Updating MoMo Number

In `templates/upgrade.html`, find and replace:
```
0772 XXX XXX   →  your real MTN number
0752 XXX XXX   →  your real Airtel number
256700000000   →  your WhatsApp number (with country code, no +)
```

---

## 📊 Plans & Limits

| Plan      | Price        | Videos/Day | Watermark |
|-----------|-------------|------------|-----------|
| Free      | 0 (4 hours) | 3          | Yes       |
| Weekly    | UGX 3,000   | 20         | No        |
| Monthly   | UGX 9,000   | 50         | No        |
| Auto Post | UGX 10,000  | 100        | No        |

---

## 🛠 Tech Stack

- **Backend:** Python / Flask
- **Video rendering:** FFmpeg (pre-installed on Render)
- **TTS (voice):** gTTS (Google Text-to-Speech, free)
- **Job queue:** Python threading + FIFO queue
- **Database:** JSON file (upgrade to PostgreSQL when you hit 100+ users)
- **Auth:** Werkzeug password hashing
- **Hosting:** Render.com

---

## ⚠️ Known Limits (Fix When Growing)

- JSON file DB → upgrade to PostgreSQL at 100+ users
- Single worker thread → add Celery + Redis at 50+ concurrent users
- No email verification → add Flask-Mail later
- Auto-post feature → job is created but posting to TikTok/IG needs API keys (future)

# Road Damage Detection & Mapping Dashboard (Bengaluru)

Mini-project prototype for **"AI-Powered Mobile Urban Intelligence Platform Using Public Transport Fleet"**.

The dashboard stores road-damage records in **SQLite**. A **Flask** backend serves them as JSON, and an interactive
**Leaflet.js + OpenStreetMap** map of Bengaluru shows them with severity-coloured markers, popups, statistics and
filters. On top of the report's scope, the project adds a working detector for uploaded photos, maintenance priority
ranking, a heatmap, charts, exports, repair tracking and a live bus-sensor simulator.

It works **out of the box with built-in sample data**, so you don't need to download the dataset first.

---

## 1. Quick start (5 minutes)

**Requirements:** Python 3.9 or newer, a web browser, and internet access for the map tiles.

### Windows
```bat
cd road-damage-dashboard
run.bat
```
`run.bat` creates a `venv` folder on first run and installs the requirements with that venv's own Python. It checks them again on every start, then opens the browser and starts the server. If something fails, the window stays open so you can read the error.

### Linux / macOS
```bash
cd road-damage-dashboard
./run.sh
```

### Manual setup (any OS)
```bash
python -m venv venv
# Windows:  venv\Scripts\activate      Linux/macOS:  source venv/bin/activate
pip install -r requirements.txt
python app.py
```
Then open **http://127.0.0.1:5000**.

On the first run the app creates `road_damage.db` with **140 sample records** spread across 18 Bengaluru localities,
plus 21 synthetic road images. To start again from fresh sample data, stop the app, delete `road_damage.db` and run it again.

### Run the automated tests
```bash
python -m pytest -q
```
35 tests cover the report's test cases TC01–TC10 (Table 8.1), the added features and the security rules.

---

## 1a. Login (two login pages)

The dashboard now opens on a login page.

| Page | Who | Demo account (own computer only) | Can do |
|---|---|---|---|
| `/login` | Citizen (normal user) | `citizen` / `citizen123` | view map, report damage with a photo, phone sensor mode |
| `/admin/login` | Municipal official / verifier | `admin` / `admin123` | everything above **plus** change status, correct the AI's damage type, verify repairs |
| `/register` | New citizen sign-up | - | creates a citizen account (password at least 8 characters) |

Passwords are stored hashed (werkzeug) in the same SQLite database (`users` table).

### Security rules (important when the app is online)

* **Demo accounts are only for your own computer.** When the app runs online (Render, Hugging Face, or `RDD_ONLINE=1`)
  the demo accounts are switched off and deleted, and their passwords are not shown on the login page.
  The main official (the administrator) comes from the settings below (`RDD_ADMIN_USERNAME`). Only this account can
  add officials, reset passwords and remove accounts, on the **Manage officials** page (`/admin/users`, button in the
  dashboard header). Other officials handle road reports only. Public sign-up (`/register`) always makes a citizen.
  `python scripts/create_user.py officer1 --role official` also works from a laptop.
* **Everything needs a login**: every page and every `/api/...` route, including photo upload and the data exports.
  Only `/api/me` is open.
* **Bus sensors use a key.** `POST /api/detections` also accepts requests with the header `X-API-Key: <RDD_SENSOR_KEY>`,
  so buses can send data without a user login (`python scripts/bus_simulator.py --api-key ...`). On your own computer,
  with no `RDD_SENSOR_KEY` set, it stays open so the simulator works as before.
* **Rate limits**: 10 wrong passwords per 5 minutes, 5 sign-ups per hour, 30 uploads per 10 minutes (per IP or user).
  If the server answers "Too many ...", wait a few minutes.

| Setting (environment variable / Space secret) | What it does |
|---|---|
| `RDD_SECRET_KEY` | Signs the login cookie. Set a long random value online. |
| `RDD_ADMIN_USERNAME`, `RDD_ADMIN_PASSWORD` | Creates the official account at start-up (password at least 10 characters). |
| `RDD_SENSOR_KEY` | Key the bus sensors send in `X-API-Key`. |
| `RDD_ONLINE=1` | Tells the app it is online (the Dockerfile sets it, so Render and Hugging Face have it automatically). |
| `RDD_DEMO_USERS=1` or `0` | Force the demo accounts on or off. |

On Render, `render.yaml` asks for the official username and password and makes the keys for you (section 1c).

## 1b. Phone sensor mode (real IMU + GPS from your mobile)

Your phone's accelerometer and GPS replace the simulated bus sensor. When the phone feels a jolt
above the threshold (default 4 m/s²), it sends a hazard with its real GPS location to the dashboard.
It appears on the map as a purple dashed **LIVE** marker. Severity: jolt ≥ 8 = High, ≥ 5 = Medium, else Low.

**Steps (Windows laptop + phone):**
1. Connect the laptop and the phone to the **same Wi-Fi** (or turn on the phone's hotspot and connect the laptop to it).
2. Double-click **`run_phone.bat`**. If Windows Firewall asks, click **Allow access**.
   The black window prints the address to open, e.g. `https://10.71.132.223:5000/phone`.
3. On the phone open that address (note **https**, not http).
   * Android Chrome: "Your connection is not private" → **Advanced** → **Proceed to … (unsafe)**.
   * iPhone Safari: **Show Details** → **visit this website** → **Visit Website**.
   This warning is normal: the app uses a self-signed certificate on your own laptop.
4. Log in (`citizen` / `citizen123`), tap **Start sensing**, and allow **Location** and (iPhone) **Motion & Orientation**.
5. Test: tap **Send one test hazard now**, or give the phone a sharp tap. On the laptop dashboard tick **Auto-refresh**.
6. In a vehicle: hold the phone firmly or put it in a holder, tick **Only report while moving**, and drive over a pothole or speed bump.

If motion does not work on iPhone: Settings → Safari → **Motion & Orientation Access** → on, then reload.
Keep the phone screen on and the page open (the page tries to keep the screen awake).

### Using it on a phone

Every page fits a phone screen. On the dashboard the buttons sit behind the **☰ menu**, filters fold away under
**Filters & map layers**, and a blue **📷 Report damage** button stays at the bottom corner. Wide tables scroll sideways.
On the live https site you can also install it like an app: Android Chrome → ⋮ → **Install app** (or **Add to Home
screen**); iPhone Safari → Share → **Add to Home Screen**. It opens full screen with the app icon. Nothing is cached
offline, so the data is always live.

## 1c. Put it online for free (Render)

This gives a public `https://...onrender.com` address, so phones work anywhere with no certificate warning.
Do section 1d (Supabase) first, so you have the database and photo values ready.

1. Go to <https://render.com> and click **Get Started**. Sign up with **GitHub** (no credit card needed).
2. In Render click **New +** (top right), then **Blueprint**.
3. Under "Connect a repository", click **Configure account / GitHub**, allow access to this repository, then pick it and click **Connect**.
4. Render reads `render.yaml` and shows a form. Fill in:
   * `RDD_ADMIN_USERNAME`: the official's login name, e.g. `officer`
   * `RDD_ADMIN_PASSWORD`: a password of at least 10 characters
   * `DATABASE_URL`: the Supabase **Session pooler** string (section 1d, step 2)
   * `RDD_S3_ENDPOINT`, `RDD_S3_REGION`, `RDD_S3_ACCESS_KEY`, `RDD_S3_SECRET_KEY`: from Supabase Storage settings (section 1d, step 4)

   `RDD_SECRET_KEY` and `RDD_SENSOR_KEY` are made automatically. Click **Deploy Blueprint**.
5. The first build takes about 5 minutes. When it says **Live**, open the `https://road-damage-dashboard-xxxx.onrender.com`
   address shown at the top. Log in at `/admin/login`. Add `/phone` for phone sensor mode.

Every push to GitHub redeploys the app automatically. To see the bus sensor key: open the service → **Environment**.

Good to know about the free plan:
* The app **sleeps after 15 minutes** without visitors. The next visit takes about 1 minute to wake it, so open it a few minutes before a demo.
  Your data is safe, because it is in Supabase.
* Free instances have 512 MB of memory, too little for PyTorch. So online, your YOLO model runs as an **ONNX** file
  with the small `onnxruntime` package instead. It is the same model with the same results. See "Use your YOLO model online" below.
  Without the ONNX file, the online app uses the rule-based detector.
* Supabase pauses a free project after about a week with no use. If the app shows database errors, open Supabase and click **Restore project**.

### Privacy: blurred photos and the privacy page

* Every uploaded photo is checked for **people's faces and vehicle number plates**, which are pixelated before the photo
  is stored or shown. The damage detector runs on the original first, so blurring never hides damage from the AI.
  The stored copy is a new JPEG without EXIF data (phone model, GPS), and the original file is deleted.
  It uses OpenCV's built-in detectors (`privacy_blur.py`), so no extra download is needed. It can miss small, side-on
  or unclear faces and plates. `RDD_BLUR=0` switches it off (not recommended online).
* Big photos are shrunk to 2048 px on upload. On the free Render plan a 16-megapixel photo takes about 20 seconds in
  total (detection + blur) and the app stays under about 390 MB of memory.
* The **Privacy policy and terms of use** page is at `/privacy` (and `/terms`), linked from the login and sign-up pages
  and the dashboard footer. Sign-up requires ticking "I agree". Set `RDD_CONTACT_EMAIL` on Render to show a contact
  e-mail on that page (otherwise `RDD_MAIL_FROM` is shown).

### Showing up in Google search

Visitors who are not logged in see the citizen login page at `/`, which Google can index. Every public page has a
title, description, icon and a preview image (`static/brand/og-image.png`) for Google, WhatsApp and LinkedIn links.
`/robots.txt` lets Google read the public pages and blocks the dashboard, admin pages, photos and the API; `/sitemap.xml`
lists the public pages.

To add the site to Google: open <https://search.google.com/search-console>, choose **URL prefix**, enter your Render
address, pick **HTML tag**, copy only the `content="..."` value into Render as `GOOGLE_SITE_VERIFICATION`, redeploy, then
click **Verify**. Then submit `sitemap.xml` under **Sitemaps** and use **URL inspection → Request indexing** for the home page.

### "Continue with Google" (citizens)

Citizens can sign up or log in with their Google account. They always get a **citizen** account; a Google account whose
e-mail belongs to an official is refused (officials log in with their password). If a citizen already registered with the
same e-mail, Google logs in to that account. The button is hidden until both settings below are set.

1. Open <https://console.cloud.google.com>, create a project (e.g. `road-damage-dashboard`).
2. **APIs & Services → OAuth consent screen** (or **Google Auth Platform → Branding**): choose **External**, fill in the
   app name, your e-mail, and add your privacy page `https://<your-app>.onrender.com/privacy`. Then **Audience → Publish app**
   so anyone can use it (only basic e-mail and profile are requested, so no Google review is needed).
3. **Clients → Create client** (or **Credentials → Create credentials → OAuth client ID**): type **Web application**.
   Under **Authorized redirect URIs** add exactly `https://<your-app>.onrender.com/auth/google/callback`. Click **Create**.
4. Copy the **Client ID** and **Client secret** into Render → **Environment** as `GOOGLE_CLIENT_ID` and
   `GOOGLE_CLIENT_SECRET` → **Save, rebuild and deploy**.

### "Forgot password" e-mails (free, Brevo)

Citizens can add an e-mail when they sign up, or later on **My account**. If they forget the password, **Forgot password?**
on the login page e-mails them a link (it works once, for 30 minutes). Render's free plan blocks normal e-mail ports,
so the app sends through Brevo's free e-mail API (300 e-mails a day):

1. Sign up at <https://www.brevo.com> (free).
2. **Senders, Domains & Dedicated IPs → Senders → Add a sender**: use your own e-mail (e.g. Gmail) and confirm the e-mail Brevo sends you.
3. **SMTP & API → API keys → Generate a new API key**, and copy it.
4. On Render: your service → **Environment** → add `BREVO_API_KEY` (the key) and `RDD_MAIL_FROM` (the sender e-mail
   from step 2) → **Save, rebuild and deploy**.

Without these settings the "Forgot password" page tells citizens to ask the administrator, who can set a new password
for anyone on the **Manage officials** page. Officials never get reset e-mails; the main administrator resets their passwords.

### Use your YOLO model online (free plan)

Do this once on the laptop that has your trained `models/road_damage.pt`:

1. Double-click **`export_onnx.bat`** (or run `python scripts/export_onnx.py`). It makes `models/road_damage.onnx`
   (about 12 MB for yolov8n, 45 MB for yolov8s).
2. Commit and push that file to GitHub (GitHub Desktop: tick `models/road_damage.onnx` → **Commit** → **Push**).
3. Render redeploys by itself. The header of the dashboard then shows **detector: YOLO model (road_damage.onnx, ONNX runtime)**.

Tested: ONNX and `.pt` gave identical labels, boxes and confidences on 68 test images. A yolov8s model at 640 px on a
12-megapixel phone photo used about 360 MB of memory at the peak (limit 512 MB) and took about 5 seconds on the free CPU.
Each time you retrain, run `export_onnx.bat` again and push the new file.

### Other option: Hugging Face Spaces (now needs PRO)

Hugging Face now asks for a PRO subscription to run Docker Spaces. If you have one, double-click
**`deploy_to_huggingface.bat`**, paste a **Write** token from <https://huggingface.co/settings/tokens>, and answer **y**
to both setup questions.

## 1d. Keep data and photos permanently (PostgreSQL + cloud storage)

On your own computer the app uses the SQLite file `road_damage.db` and the folder `static/uploads/`. Nothing to set up.

Online, the server's disk is wiped on every restart, so set up a free **Supabase** project. It gives both a
PostgreSQL database and photo storage:

1. Sign up at <https://supabase.com> and click **New project**. Pick the region closest to your users (Mumbai = `ap-south-1`)
   and save the database password somewhere safe.
2. **Database:** click **Connect** at the top of the project. Copy the **Session pooler** connection string
   (it starts with `postgresql://`) and put your database password in place of `[YOUR-PASSWORD]`.
   Use the pooler string, because most free hosts (Render too) can't reach the "Direct connection" address.
3. **Photos:** open **Storage**, then **New bucket**, name it `road-photos`, and keep it **private** (photos are
   served only to logged-in users through the app).
4. In **Storage, Settings (S3 Connection)**, copy the **Endpoint** and **Region**, then **New access key** and copy
   the access key ID and the secret access key.
5. Paste these values into Render (section 1c, step 4).

The app creates its tables by itself on the first start. When it starts online with an empty database it does
**not** add the 140 fake sample records (set `RDD_SAMPLE_DATA=1` if you want them for a demo).

| Setting | What it does |
|---|---|
| `DATABASE_URL` | PostgreSQL connection string. Not set = SQLite file. |
| `RDD_S3_BUCKET`, `RDD_S3_ENDPOINT`, `RDD_S3_REGION`, `RDD_S3_ACCESS_KEY`, `RDD_S3_SECRET_KEY` | Photo bucket (Supabase Storage, Cloudflare R2 or AWS S3). Not set = `static/uploads/`. |
| `RDD_SAMPLE_DATA=1` or `0` | Force the fake sample records on or off (default: on locally, off online). |

Other hosts work the same way: Neon or Render for PostgreSQL, Cloudflare R2 or AWS S3 for photos.
When the app starts it prints which database and photo storage it is using.
The extra packages are in `requirements-cloud.txt` (the Dockerfile installs them).
Back-ups: Supabase's free plan has no automatic daily back-ups, so export the data regularly from the dashboard
(**Export CSV**), or upgrade the plan when the project goes live for real.

## 2. What is in the dashboard

| Area | What it shows |
|---|---|
| Header | Which detector is active, the **Report damage** button, and CSV / GeoJSON export |
| Stat tiles | Total detections, open, high-severity open, critical priority, repaired, new in last 7 days |
| Filters (left) | Damage type, severity, repair status, data source, area, date range, text search |
| Map (centre) | Markers coloured by severity (green Low, amber Medium, red High, purple dashed ring for live bus data). Repaired hazards leave the map, a heatmap toggle, and a legend |
| Marker popup | Road image, type, severity, confidence, timestamp, area, coordinates, priority, report count, source, a status dropdown (Reported / In Progress), and a **Verify with a new photo** button |
| Priority list (right) | Top 10 open hazards ranked by maintenance priority. Click a row to fly to it on the map |
| Charts | By damage type, by severity, weekly trend, and top areas with open hazards |
| Records table | All filtered records. Click a column to sort it, or click a row to locate it on the map |

Every filter updates the map, tiles, charts, priority list, table **and** the export links together.

---

## 3. Report requirements → implementation

| Report requirement (Ch. 4.4 / 7.4) | Where |
|---|---|
| Interactive Bengaluru map (Leaflet + OSM) | `static/js/dashboard.js` (map section) |
| Damage locations as markers, severity colours | `markerStyle()` in `dashboard.js` |
| Popup with type, severity, confidence, timestamp and image | `popupHtml()` in `dashboard.js` |
| Popup without image works (TC10) | "No image available" placeholder; test `test_tc10_record_without_image` |
| Total, damage-type and severity counts | `/api/stats` + stat tiles and charts |
| Filter by damage type / severity | Filter panel → `/api/detections?type=…&severity=…` |
| Records read from the database, returned as JSON | `database.py`, `app.py` |
| Table 6.1 record fields, including `data_source` | `road_events` table in `database.py` |
| Flask-CORS | enabled in `app.py` |
| Designed for future live sensor data | `POST /api/detections` + `scripts/bus_simulator.py` |

---

## 4. Features added beyond the report

1. **Image upload with automatic detection and exact location.** Click **Report damage** and pick a road photo. The
   location is taken, in this order, from: (a) the **GPS stored inside the photo** (EXIF), (b) your **device GPS**,
   shown with its accuracy in metres, or (c) the spot you **click on the map**. The pin can be dragged to the exact
   spot. iPhone **.heic** photos are supported. The app finds
   the damage, draws boxes on the image, assigns type, severity and confidence, and saves the record.
2. **Two detection engines** (`detector.py`):
   * **YOLO**: a real trained deep-learning detector. It is used automatically when `models/road_damage.pt` exists
     (see section 6 to train one).
   * **Demo computer-vision detector (fallback)**: rule-based, needs only NumPy and Pillow, so the app runs on any
     laptop before a model is trained. It finds regions much darker than the road and classifies them by shape and
     thickness (thick dark region = pothole, thin line = crack, crack network = alligator, many small patches = rough
     road, yellow/black band = speed bump). It is **not AI and is often wrong on real photos**: shadows, wet patches,
     dark vehicles and perspective all confuse it. The header badge always shows which engine is active, and upload
     results carry a warning while the fallback is in use.
   * **Human correction:** if a detection has the wrong type, fix it from the marker popup (type dropdown → Save).
3. **Maintenance priority score (0–100)** with a top-10 list (`priority.py`). The formula is simple to explain:
   severity (up to 50) + confidence × 15 + 5 per repeat report (up to 20) + 3 per other open hazard within 300 m (up to 15).
   Score 70 or more is Critical, 50–69 High, 30–49 Medium. Repaired hazards score 0.
4. **Duplicate merging.** A new report of the same damage type within 20 m of an open hazard raises that hazard's
   `report_count` (and its severity if the new one is worse) instead of adding a second marker. Repeat reports
   increase the priority.
5. **AI repair verification (no manual delete).** Nobody can delete a hazard or mark it Repaired by hand. The only
   way a hazard leaves the map is proof from a photo:
   * Upload a **new photo of the same spot** (or click **Repaired? Verify with a new photo** in a hazard's popup).
   * If the detector finds **no damage** in the photo, every open hazard within **25 m** of the photo's location is
     marked **Repaired** automatically and disappears from the map.
   * Detections below **45 % confidence** are ignored everywhere (set `RDD_MIN_CONF` to change it). The model
     gives weak hits like these on clean roads (roadside grass, fences, shadows) and on a fresh asphalt patch, so
     they no longer create a new hazard, and they can't keep a repaired hazard open.
   * With **Verify with a new photo**, only that hazard is checked: it is marked Repaired if the photo no longer shows
     that damage (cracks count as one kind, potholes and rough road as another). Other, unrelated damage in the
     same photo is saved as its own report.
   * Citizens' photos never close a hazard, but a photo that looks repaired doesn't add a new one either.
   * If the photo **still shows damage**, the hazard stays and its report count (and priority) goes up.
   * Every verified repair goes into the **Repair history** table with **before and after photos**, the time, and which detector verified it.
   * Staff can still set **In Progress** to show work has started.
   Use `static/images/samples/repaired_road_1.jpg` (a clean road) to demo this.
6. **Heatmap layer** that shows hotspots, weighted by severity and number of reports.
7. **Charts**: damage type, severity, 12-week trend, and top areas.
8. **Export** the currently filtered records as **CSV** (for Excel) or **GeoJSON** (for QGIS or geojson.io).
9. **Live bus sensor simulator** (`scripts/bus_simulator.py`). A simulated bus drives an Outer Ring Road route. When
   its simulated accelerometer detects a jolt above 3 m/s², it sends a hazard to the API with
   `data_source = live_sensor`. This demonstrates the report's "future real-time workflow".
10. **Kaggle dataset importer** (`scripts/import_kaggle_dataset.py`) that does the report's data preparation steps
    automatically.
11. **YOLO training script** (`scripts/train_yolo.py`), including a `--synthetic-demo` mode that tests the whole
    training pipeline without any download.
12. **Area names**: every record is tagged with the nearest Bengaluru locality, which you can filter and chart.
13. **Records table, date-range filter, text search and auto-refresh.**
14. **Automated tests** (pytest) for TC01–TC10 and the new features.
15. All JS/CSS libraries are bundled in `static/vendor/`, so no CDN is needed. Only the map tiles need internet.

---

## 5. Demo script for the presentation

1. Start the app and walk through the tiles, the map, the legend and a popup with its image.
2. Filter to **Pothole + High** to show that the map, counts, charts and table all update.
3. Turn on **Heatmap** to show the hotspots around Silk Board, Marathahalli and KR Puram.
4. Click the first row in **Maintenance priority** and explain the score formula.
5. Open the top hazard's popup and click **Repaired? Verify with a new photo**. Upload
   `static/images/samples/repaired_road_1.jpg`. The AI finds no damage, so the hazard disappears from the map and
   shows in **Repair history** with before and after photos. Upload `pothole_1.jpg` at the same spot to show that a damaged photo does *not* clear it.
6. Click **Report damage**, upload `static/images/samples/pothole_1.jpg`, click a point on the map and click
   **Run detection & save**. Show the annotated result and the new marker.
7. Tick **Auto-refresh**, then in a second terminal run:
   ```bash
   python scripts/bus_simulator.py
   ```
   Purple-ringed live markers appear along the bus route.
8. Click **Export CSV** to download the filtered data.

---

## 6. Using the real Kaggle dataset (optional)

Dataset: *MWPD + RDD_INDIA_JAPAN* on Kaggle (`badri467/mwpd-rdd-india-japan-dataset`).
Download it, unzip it, and check its licence for your submission.

### 6a. Show real images on the dashboard
```bash
python scripts/import_kaggle_dataset.py --dataset-dir "C:/datasets/mwpd-rdd-india-japan" --limit 300 --replace
```
* The importer reads YOLO labels (`labels/*.txt` + `data.yaml`) or Pascal-VOC XML files.
* It uses images whose file name contains "India" when there are any. Pass `--all-countries` to use all images.
* It maps labels to dashboard categories: D00 → Longitudinal Crack, D10 → Transverse Crack, D20 → Alligator Crack,
  D40 / pothole → Pothole, and also manhole, speed bump and rough/patch.
* Severity comes from the size of the largest damage box. Confidence is set to 1.0 because these are ground-truth labels, not predictions.
* `--replace` removes the old dataset-source records (the synthetic samples) first.

### 6b. Train the real AI model (YOLO) - recommended

**The project does not ship with a trained model.** The open road-damage models I could find have no clear licence,
and the RDD2022 download links were not reachable from where I built this. You train the model yourself on the
report's dataset, which also gives you real accuracy numbers for the report.

**Easiest: marimo molab (free GPU).** Go to molab.marimo.io and create a new notebook. Open the file panel in the
sidebar, upload `notebooks/train_on_molab.py`, and open it. Then:
1. Turn on the **GPU** with the notebook specs button in the top bar.
2. Upload this project zip and your `kaggle.json` (Kaggle → Settings → API → Create New Token) into the two upload boxes.
3. Click **Download the Kaggle dataset**, then **Start training**. Keep the tab open: molab stops a notebook after 90 minutes idle.
4. Download `road_damage.pt` and the charts from the buttons at the end, and test it on your own photo.

If molab only shows the `.py` file as code in the side panel, use the one-cell version instead: upload the zip and
`kaggle.json`, then paste all of `notebooks/molab_one_cell.py` into the notebook's single Python cell and run it.

Expected time: **about 30–60 minutes with the GPU**. Without a GPU, the notebook switches by itself to a smaller,
faster setup (YOLOv8n, about 2000 images, 20 epochs, 416 px). That takes **about 1–2 hours** on molab's 4 CPUs and gives
a less accurate model.

**Or Google Colab (free GPU, about 1 hour).** Open `notebooks/train_on_colab.ipynb` in Colab
(colab.research.google.com → Upload), choose *Runtime → T4 GPU*, and run the cells top to bottom. The notebook will:
1. ask you to upload this project zip and your `kaggle.json` (Kaggle → Settings → API → Create New Token),
2. download the MWPD + RDD_INDIA_JAPAN dataset,
3. train YOLOv8s for 60 epochs and print **precision, recall, mAP50 and per-class mAP50**,
4. let you test it on your own photos,
5. download `road_damage.pt` plus the training charts (PR curve, confusion matrix) for the report.

Then, on the laptop:
```bash
pip install -r requirements-yolo.txt     # PyTorch + Ultralytics (CPU is fine for detection)
# copy road_damage.pt into the models/ folder
python app.py                            # header now shows "detector: YOLO model"
```

**On a laptop with an NVIDIA GPU** you can train locally instead:
```bash
pip install -r requirements-yolo.txt
python scripts/train_yolo.py --dataset-dir "C:/datasets/mwpd-rdd-india-japan" --model yolov8s.pt --epochs 60 --device 0
```
`--dataset-dir` finds the dataset's `data.yaml`, or converts RDD-style Pascal-VOC `.xml` labels by itself. Add `--india-only` to train only on Indian images. Training on a CPU works but takes many hours.

**What accuracy to expect:** published YOLOv8 results on RDD India/Japan data are roughly **mAP50 0.5–0.65**.
Potholes and alligator cracks are detected best, and thin cracks are hardest. Report the numbers your own training prints.

To check the training pipeline without any download:
```bash
python scripts/train_yolo.py --synthetic-demo
```
This trains on generated images only. Delete `models/road_damage.pt` afterwards, because it is useless on real photos.

To force the demo detector even when a model exists, set the environment variable `RDD_DETECTOR=heuristic`.

---

## 7. Getting the exact location of a photo

* **Phone photo with location turned on in the camera:** the GPS is read from the photo, which is the most exact.
  But many phone browsers, WhatsApp and Instagram **remove the GPS** from photos when you upload them. For the best
  result, copy the original photo to the laptop (USB or Google Drive), not through WhatsApp.
* **No GPS in the photo:** the dashboard asks for your **device location**. On a laptop this is only a Wi-Fi
  estimate (often ±50–500 m), so drag the pin to the exact spot, or click the spot on the map.
* **Using the dashboard on your phone** (taking photos on the road): browsers share GPS only with `https` pages or
  `localhost`. Start the server like this:
  ```bash
  pip install cryptography
  python app.py --https
  ```
  Then open `https://<laptop-IP>:5000` on the phone (same Wi-Fi; find the IP with `ipconfig`). Accept the
  certificate warning once. "Use my current location" will then use the phone's real GPS (usually ±5–15 m).

## 8. REST API

| Method | URL | Purpose |
|---|---|---|
| GET | `/api/detections` | List open hazards (add `include_repaired=1` for all). Filters: `type`, `severity`, `status`, `source`, `area`, `from`, `to`, `q` (comma-separate several values) |
| GET | `/api/detections/<id>` | One record, with its priority |
| POST | `/api/detections` | Add a record (JSON). Used by live sensors. Merges duplicates |
| PATCH | `/api/detections/<id>` | Update `status` (Reported / In Progress), `severity` or `notes`. Setting Repaired by hand returns 403 |
| GET | `/api/repairs` | Repair history (AI-verified repairs) |
| POST | `/api/photo-gps` | Read the GPS location stored in a photo |
| GET | `/api/stats` | Counts for the tiles and charts |
| GET | `/api/priority?limit=10` | Maintenance ranking |
| POST | `/api/detect` | Multipart upload (`image`, optional `latitude`/`longitude`, `save`). Runs detection. A clean photo verifies nearby hazards as repaired |
| GET | `/api/export.csv`, `/api/export.geojson` | Download the filtered records |
| GET | `/api/meta` | Categories, areas and the active detector |

Example of a live sensor post:
```bash
curl -X POST http://127.0.0.1:5000/api/detections -H "Content-Type: application/json" \
  -d '{"latitude":12.9177,"longitude":77.6238,"damage_type":"Pothole","severity":"High","confidence":0.9,"data_source":"live_sensor","bus_id":"KA-01-F-5001"}'
```

---

## 9. Project structure
```
road-damage-dashboard/
├── app.py                    Flask backend + REST API
├── database.py               SQLite / PostgreSQL storage, queries, duplicate merging, Bengaluru localities
├── storage.py                Photo storage: local folder or S3-compatible bucket (Supabase, R2, S3)
├── detector.py               YOLO + demo computer-vision detector, EXIF GPS reader, box drawing
├── priority.py               Maintenance priority score
├── sample_data.py            Synthetic sample images + 140 seed records
├── templates/index.html      Dashboard page
├── static/
│   ├── css/style.css
│   ├── js/dashboard.js       Map, filters, charts, priority list, upload
│   ├── vendor/               Leaflet, Leaflet.heat, Chart.js (bundled, no CDN)
│   ├── images/samples/       Synthetic sample images (marked "SYNTHETIC SAMPLE")
│   └── uploads/              Uploaded and annotated photos
├── scripts/
│   ├── bus_simulator.py      Live bus sensor demo
│   ├── import_kaggle_dataset.py
│   └── train_yolo.py
├── models/                   Put road_damage.pt here (created by train_yolo.py)
├── notebooks/train_on_molab.py      Train the YOLO model on marimo molab (free GPU)
├── notebooks/train_on_colab.ipynb   Same, for Google Colab
├── tests/test_app.py         pytest test cases (TC01–TC10 and more)
├── requirements.txt          Core dependencies (small)
├── requirements-yolo.txt     Optional YOLO dependencies
├── requirements-cloud.txt    Optional PostgreSQL + bucket dependencies (online)
├── run.bat / run.sh          One-click start
```

---

## 10. Honest limitations (keep these in the report)

* The map coordinates are **sample Bengaluru locations**, because the dataset images have no GPS. Uploaded photos with GPS use their real location.
* The built-in sample images are **synthetic drawings** and are stamped as such. Import the Kaggle dataset for real photos.
* **No trained AI model is included.** Until you train one (section 6b), detection uses the rule-based fallback,
  which is unreliable on real photos (for example, it can call a pothole a crack). Do not report accuracy for the
  fallback. Report the YOLO mAP from your own training.
* The bus simulator generates simulated accelerometer data. Phone sensor mode (section 1b) uses the phone's real IMU + GPS, but a jolt-only rule cannot tell a pothole from a speed bump or a phone being dropped.
* Repair verification depends on the detector. With the demo detector, a photo taken from far away, a dark shadow,
  or a different angle can give a wrong result. A trained YOLO model makes verification much more reliable. For
  stricter checks you could require two clean photos, or a clean photo plus a supervisor's approval.
* Login, rate limits and a sensor key are in place (section 1a), and data and photos can be kept permanently in
  PostgreSQL and a cloud bucket (section 1d). Without those settings, a free host loses new data on restart.

## 11. Troubleshooting

* **The map is grey or blank:** the OpenStreetMap tiles need internet. Markers still appear.
* **`python` is not found (Windows):** install Python from python.org and tick "Add Python to PATH".
* **Port 5000 is busy (often on macOS because of AirPlay):** run `PORT=5050 python app.py` (or `set PORT=5050` on Windows) and open that port.
* **The upload says "no location":** the photo has no GPS. Click **Use my current location**, or click the exact spot on the map, then upload again.
* **"Use my current location" does nothing:** the page must be opened as `http://127.0.0.1:5000` (or with `--https`), and the browser must be allowed to use location.

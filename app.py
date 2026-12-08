import random
import os
import re
import uuid
import json
import urllib.request
import urllib.error
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, flash, abort
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from werkzeug.utils import secure_filename
from models import db, User, LostItem, FoundItem, Claim, RecoveryRecord, Notification

app = Flask(__name__)
app.config['SECRET_KEY'] = 'nust-bulawayo-lost-found-secret-2026'
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(BASE_DIR, 'instance', 'nust_lost_found.db')
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'connect_args': {'timeout': 30}}

from sqlalchemy import event
from sqlalchemy.engine import Engine

@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA busy_timeout=30000;")
    cursor.close()
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = os.path.join('static', 'uploads')
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# --- BREVO TRANSACTIONAL EMAIL CONFIGURATION ---
BREVO_API_KEY = os.environ.get('BREVO_API_KEY', '')
SENDER_EMAIL = os.environ.get('NUST_SENDER_EMAIL', '')

db.init_app(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'

CATEGORIES = [
    'Student/Staff ID Card', 'Phones & Tablets', 'Laptops & Accessories',
    'Wallets & Money', 'Keys', 'Bags & Backpacks', 'Books & Notebooks', 'Clothing & Other'
]

CAMPUS_LOCATIONS = [
    'Main Library', 'Administration Block', 'Commerce Building',
    'Applied Sciences Building', 'Engineering Complex', 'Student Union / Cafeteria',
    'Campus Hostels', 'Main Gate / Security Office', 'Sports Complex'
]

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != 'ADMIN':
            abort(403)
        return f(*args, **kwargs)
    return decorated

# ---------------- EMAIL HELPER (NON-BLOCKING) ----------------

def _send_email_worker(to_email: str, subject: str, body: str):
    if not BREVO_API_KEY or not SENDER_EMAIL:
        print(f"\n[EMAIL SIMULATION -> {to_email}] Subject: {subject}\n{body}\n")
        return
    payload = {
        "sender": {"name": "NUST Lost & Found", "email": SENDER_EMAIL},
        "to": [{"email": to_email}],
        "subject": subject,
        "textContent": body
    }
    req = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "accept": "application/json",
            "api-key": BREVO_API_KEY,
            "content-type": "application/json"
        },
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            print(f"[BREVO SUCCESS] Email accepted for {to_email}. HTTP status: {response.status}")
    except urllib.error.HTTPError as exc:
        print(f"[BREVO ERROR {exc.code}] {exc.read().decode('utf-8', errors='replace')}")
    except Exception as exc:
        print(f"[EMAIL ERROR] Failed to send to {to_email}: {exc}")

def send_email_alert(to_email: str, subject: str, body: str):
    _send_email_worker(to_email, subject, body)

# ---------------- VALIDATION & MATCHING ENGINE ----------------

def is_missing(val):
    return not val or val.strip() == '' or val.strip().lower() == 'unknown'

def is_valid_nust_account(reg_number: str, email: str, role: str) -> tuple[bool, str]:
    reg_number = reg_number.strip().upper()
    email = email.strip().lower()
    if role == 'STUDENT':
        if not re.match(r'^N0\d{7}[A-Z]$', reg_number):
            return False, "Invalid NUST Student ID format (expected e.g. N02644186T)."
        expected_email = f"{reg_number.lower()}@students.nust.ac.zw"
        if email != expected_email:
            return False, f"Student email must match your official NUST address: {expected_email}"
    elif role == 'STAFF':
        if not email.endswith('@nust.ac.zw') or email.endswith('@students.nust.ac.zw'):
            return False, "Staff must register with an official @nust.ac.zw email address."
    return True, ""

def calculate_match_score(lost: LostItem, found: FoundItem) -> int:
    if lost.category == 'Student/Staff ID Card' or found.category == 'Student/Staff ID Card':
        if lost.category != found.category:
            return 0
        # Compare Document Type (stored in item_name)
        if is_missing(lost.item_name) or is_missing(found.item_name):
            return 0
        if lost.item_name.strip().lower() != found.item_name.strip().lower():
            return 0

        # Highest priority: exact match on Student Reg / Document Number (stored in identification_marks)
        if not is_missing(lost.identification_marks) and not is_missing(found.identification_marks):
            return 100 if lost.identification_marks.strip().lower() == found.identification_marks.strip().lower() else 0

        # Fallback when finder omitted ID number: compare Full Name on Document (stored in brand)
        if not is_missing(lost.brand) and not is_missing(found.brand):
            if lost.brand.strip().lower() == found.brand.strip().lower():
                return 80
        return 0

    score = 0
    available = 0

    if not is_missing(lost.item_name) and not is_missing(found.item_name):
        available += 30
        if (lost.item_name.strip().lower() in found.item_name.strip().lower() or
                found.item_name.strip().lower() in lost.item_name.strip().lower()):
            score += 30

    if not is_missing(lost.brand) and not is_missing(found.brand):
        available += 20
        if lost.brand.strip().lower() == found.brand.strip().lower():
            score += 20

    if not is_missing(lost.model) and not is_missing(found.model):
        available += 40
        if lost.model.strip().lower() == found.model.strip().lower():
            score += 40

    if not is_missing(lost.colour) and not is_missing(found.colour):
        available += 10
        if lost.colour.strip().lower() == found.colour.strip().lower():
            score += 10

    return int((score * 100) / available) if available > 0 else 0

def save_uploaded_image(file_storage):
    if not file_storage or file_storage.filename == '':
        return None
    filename = secure_filename(file_storage.filename)
    unique_name = f"{uuid.uuid4().hex}_{filename}"
    file_storage.save(os.path.join(app.config['UPLOAD_FOLDER'], unique_name))
    return unique_name

def create_match_notification(lost: LostItem, found: FoundItem, score: int):
    claim_link = url_for('found_detail', item_id=found.id)
    msg_text = (
        f"Potential Match ({score}%): Your lost '{lost.item_name}' ({lost.report_code}) "
        f"matches found report {found.report_code} at {found.location}."
    )
    notif = Notification(
        user_id=lost.user_id,
        message=msg_text,
        link_url=claim_link,
        link_label="Verify & Claim Now"
    )
    db.session.add(notif)

    owner = User.query.get(lost.user_id)
    if owner:
        send_email_alert(
            owner.email,
            f"NUST Lost & Found: Possible Match ({score}%) for {lost.report_code}",
            f"Hello {owner.full_name},\n\n{msg_text}\n\nLog in to the NUST Lost & Found Portal to verify your ownership details and submit a claim.\n\nRegards,\nNUST Campus Security"
        )

def run_matching_for_lost(lost_item: LostItem):
    found_items = FoundItem.query.filter(FoundItem.status.in_(['FOUND', 'POSSIBLE MATCH'])).all()
    for found in found_items:
        score = calculate_match_score(lost_item, found)
        if score >= 60:
            lost_item.status = 'POSSIBLE MATCH'
            found.status = 'POSSIBLE MATCH'
            create_match_notification(lost_item, found, score)

def run_matching_for_found(found_item: FoundItem):
    lost_items = LostItem.query.filter(LostItem.status.in_(['LOST', 'POSSIBLE MATCH'])).all()
    for lost in lost_items:
        score = calculate_match_score(lost, found_item)
        if score >= 60:
            lost.status = 'POSSIBLE MATCH'
            found_item.status = 'POSSIBLE MATCH'
            create_match_notification(lost, found_item, score)

# ---------------- PUBLIC & AUTH ROUTES ----------------

@app.route('/')
def index():
    recent_lost = LostItem.query.order_by(LostItem.created_at.desc()).limit(4).all()
    recent_found = FoundItem.query.order_by(FoundItem.created_at.desc()).limit(4).all()
    stats = {
        'lost_count': LostItem.query.count(),
        'found_count': FoundItem.query.count(),
        'recovered_count': RecoveryRecord.query.count()
    }
    return render_template('index.html', recent_lost=recent_lost, recent_found=recent_found, stats=stats)

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        if not request.form.get('privacy_consent'):
            flash('You must agree to the NUST Lost & Found Data Privacy Notice to register.', 'danger')
            return redirect(url_for('register'))

        reg_number = request.form['reg_number'].strip().upper()
        email = request.form['email'].strip().lower()
        role = request.form.get('role', 'STUDENT')

        valid, error_msg = is_valid_nust_account(reg_number, email, role)
        if not valid:
            flash(error_msg, 'danger')
            return redirect(url_for('register'))

        existing = User.query.filter((User.reg_number == reg_number) | (User.email == email)).first()
        if existing:
            if not existing.is_verified:
                flash('This NUST account already exists but is unverified. Enter your 6-digit OTP below.', 'warning')
                return redirect(url_for('verify_email', user_id=existing.id))
            flash('Registration number or email is already registered.', 'danger')
            return redirect(url_for('register'))

        otp = f"{random.randint(100000, 999999)}"
        user = User(
            reg_number=reg_number,
            full_name=request.form['full_name'].strip(),
            department=request.form['department'].strip(),
            email=email,
            phone=request.form['phone'].strip(),
            role=role,
            is_verified=False,
            otp_code=otp
        )
        user.set_password(request.form['password'])
        db.session.add(user)
        db.session.commit()

        send_email_alert(
            user.email,
            "NUST Lost & Found: Verify Your NUST Email Address",
            f"Hello {user.full_name},\n\nYour 6-digit NUST Lost & Found verification code is: {otp}\n\nEnter this code on the verification screen to activate your account.\n\nRegards,\nNUST Campus Security"
        )
        flash(f'A 6-digit verification code has been sent to {user.email}.', 'info')
        return redirect(url_for('verify_email', user_id=user.id))

    return render_template('register.html')


@app.route('/verify-email/<int:user_id>', methods=['GET', 'POST'])
def verify_email(user_id):
    user = User.query.get_or_404(user_id)
    if user.is_verified:
        return redirect(url_for('login'))

    if request.method == 'POST':
        entered_otp = request.form['otp_code'].strip()
        if entered_otp == user.otp_code:
            user.is_verified = True
            user.otp_code = None
            db.session.commit()
            flash('Email verified! Your NUST account is now active. Please log in.', 'success')
            return redirect(url_for('login'))
        flash('Invalid verification code. Please check your NUST email inbox and try again.', 'danger')

    return render_template('verify_email.html', user=user)


@app.route('/resend-otp/<int:user_id>', methods=['POST'])
def resend_otp(user_id):
    user = User.query.get_or_404(user_id)
    if not user.is_verified:
        user.otp_code = f"{random.randint(100000, 999999)}"
        db.session.commit()
        send_email_alert(
            user.email,
            "NUST Lost & Found: New Verification Code",
            f"Hello {user.full_name},\n\nYour new 6-digit verification code is: {user.otp_code}\n\nRegards,\nNUST Campus Security"
        )
        flash(f'A new 6-digit code has been sent to {user.email}.', 'info')
    return redirect(url_for('verify_email', user_id=user.id))


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email_or_reg = request.form['identifier'].strip()
        password = request.form['password']
        user = User.query.filter(
            (User.email == email_or_reg.lower()) | (User.reg_number == email_or_reg.upper())
        ).first()
        if user and user.check_password(password):
            if not user.is_verified:
                flash('Please verify your NUST email address before logging in.', 'warning')
                return redirect(url_for('verify_email', user_id=user.id))
            login_user(user)
            return redirect(url_for('admin_dashboard' if user.role == 'ADMIN' else 'dashboard'))
        flash('Invalid credentials. Check your NUST ID/Email and password.', 'danger')
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('index'))

# ---------------- USER DASHBOARD & REPORTING ----------------

@app.route('/dashboard')
@login_required
def dashboard():
    my_lost = LostItem.query.filter_by(user_id=current_user.id).order_by(LostItem.created_at.desc()).all()
    my_found = FoundItem.query.filter_by(user_id=current_user.id).order_by(FoundItem.created_at.desc()).all()
    my_claims = Claim.query.filter_by(claimant_id=current_user.id).order_by(Claim.created_at.desc()).all()
    notifications = Notification.query.filter_by(user_id=current_user.id).order_by(Notification.created_at.desc()).all()
    return render_template('dashboard.html', my_lost=my_lost, my_found=my_found, my_claims=my_claims, notifications=notifications)

@app.route('/report-lost', methods=['GET', 'POST'])
@login_required
def report_lost():
    if request.method == 'POST':
        next_num = (db.session.query(db.func.max(LostItem.id)).scalar() or 0) + 1
        item = LostItem(
            report_code=f"LOST-{next_num}",
            user_id=current_user.id,
            category=request.form['category'],
            item_name=request.form['item_name'].strip(),
            brand=request.form.get('brand', 'Unknown').strip() or 'Unknown',
            model=request.form.get('model', 'Unknown').strip() or 'Unknown',
            colour=request.form.get('colour', 'Unknown').strip() or 'Unknown',
            location=request.form['location'],
            date_lost=request.form['date_lost'],
            specifications=request.form.get('specifications', '').strip(),
            identification_marks=request.form['identification_marks'].strip(),
            image_filename=save_uploaded_image(request.files.get('image'))
        )
        db.session.add(item)
        db.session.flush()
        run_matching_for_lost(item)
        db.session.commit()
        flash(f'Lost item reported ({item.report_code})!', 'success')
        return redirect(url_for('dashboard'))
    return render_template('report_lost.html', categories=CATEGORIES, locations=CAMPUS_LOCATIONS)

@app.route('/report-found', methods=['GET', 'POST'])
@login_required
def report_found():
    if request.method == 'POST':
        next_num = (db.session.query(db.func.max(FoundItem.id)).scalar() or 0) + 1
        item = FoundItem(
            report_code=f"FOUND-{next_num}",
            user_id=current_user.id,
            category=request.form['category'],
            item_name=request.form['item_name'].strip(),
            brand=request.form.get('brand', 'Unknown').strip() or 'Unknown',
            model=request.form.get('model', 'Unknown').strip() or 'Unknown',
            colour=request.form.get('colour', 'Unknown').strip() or 'Unknown',
            location=request.form['location'],
            date_found=request.form['date_found'],
            specifications=request.form.get('specifications', '').strip(),
            identification_marks=request.form['identification_marks'].strip(),
            custody=request.form['custody'],
            image_filename=save_uploaded_image(request.files.get('image'))
        )
        db.session.add(item)
        db.session.flush()
        run_matching_for_found(item)
        db.session.commit()
        flash(f'Found item logged ({item.report_code}). Thank you for helping the NUST community!', 'success')
        return redirect(url_for('dashboard'))
    return render_template('report_found.html', categories=CATEGORIES, locations=CAMPUS_LOCATIONS)

# ---------------- SEARCH, BROWSE & OWNERSHIP VERIFICATION ----------------

@app.route('/browse')
def browse():
    q = request.args.get('q', '').strip()
    cat = request.args.get('category', '')
    loc = request.args.get('location', '')

    lost_query = LostItem.query
    found_query = FoundItem.query

    if q:
        lost_query = lost_query.filter(LostItem.item_name.ilike(f'%{q}%') | LostItem.brand.ilike(f'%{q}%'))
        found_query = found_query.filter(FoundItem.item_name.ilike(f'%{q}%') | FoundItem.brand.ilike(f'%{q}%'))
    if cat:
        lost_query = lost_query.filter_by(category=cat)
        found_query = found_query.filter_by(category=cat)
    if loc:
        lost_query = lost_query.filter_by(location=loc)
        found_query = found_query.filter_by(location=loc)

    return render_template(
        'browse.html',
        lost_items=lost_query.order_by(LostItem.created_at.desc()).all(),
        found_items=found_query.order_by(FoundItem.created_at.desc()).all(),
        categories=CATEGORIES,
        locations=CAMPUS_LOCATIONS
    )

@app.route('/found/<int:item_id>', methods=['GET', 'POST'])
@login_required
def found_detail(item_id):
    item = FoundItem.query.get_or_404(item_id)

    # Check if this user already submitted a claim for this exact item
    existing_claim = Claim.query.filter_by(
        found_item_id=item.id,
        claimant_id=current_user.id
    ).filter(Claim.status.in_(['PENDING', 'APPROVED'])).first()

    if request.method == 'POST':
        if existing_claim:
            flash('You have already submitted an active claim for this item.', 'warning')
            return redirect(url_for('dashboard'))

        if item.user_id == current_user.id:
            flash('You cannot claim an item that you reported finding yourself.', 'danger')
            return redirect(url_for('found_detail', item_id=item.id))

        provided_marks = request.form['provided_marks'].strip()
        additional_proof = request.form.get('additional_proof', '').strip()

        if item.category == 'Student/Staff ID Card':
            if len(additional_proof) < 5:
                flash('To protect ID holders, you must provide secondary ownership details (e.g., Department, Date of Birth, or card details) in addition to your name/ID number.', 'danger')
                return redirect(url_for('found_detail', item_id=item.id))
            id_num_matched = (
                not is_missing(item.identification_marks) and
                item.identification_marks.lower() in provided_marks.lower()
            )
            admin_note = (
                'ID number matched; verify secondary details & physical ID at handover.'
                if id_num_matched
                else 'ID claim requires manual Security Admin verification (do not approve on name alone).'
            )
        else:
            auto_verified = (
                not is_missing(item.identification_marks) and
                provided_marks.lower() == item.identification_marks.lower()
            )
            admin_note = 'Exact ID mark match detected by system.' if auto_verified else 'Requires manual verification by Security Admin.'

        claim = Claim(
            found_item_id=item.id,
            claimant_id=current_user.id,
            provided_marks=provided_marks,
            additional_proof=additional_proof,
            status='PENDING',
            admin_notes=admin_note
        )
        item.status = 'UNDER CLAIM'
        db.session.add(claim)
        db.session.commit()
        flash('Claim submitted! Campus Security / Admin will review your verification details.', 'info')
        return redirect(url_for('dashboard'))

    return render_template('item_detail.html', item=item, existing_claim=existing_claim)

@app.route('/collection-pass/<int:recovery_id>')
@login_required
def collection_pass(recovery_id):
    record = RecoveryRecord.query.get_or_404(recovery_id)
    if record.claimant_id != current_user.id and current_user.role != 'ADMIN':
        abort(403)
    return render_template('collection_pass.html', record=record)

# ---------------- ADMIN DASHBOARD & MODERATION ----------------

@app.route('/admin')
@login_required
@admin_required
def admin_dashboard():
    claims = Claim.query.order_by(Claim.created_at.desc()).all()
    users = User.query.all()
    lost_items = LostItem.query.order_by(LostItem.created_at.desc()).all()
    found_items = FoundItem.query.order_by(FoundItem.created_at.desc()).all()
    recoveries = RecoveryRecord.query.order_by(RecoveryRecord.released_at.desc()).all()
    return render_template(
        'admin.html',
        claims=claims,
        users=users,
        lost_items=lost_items,
        found_items=found_items,
        recoveries=recoveries
    )

@app.route('/admin/claim/<int:claim_id>/<action>', methods=['POST'])
@login_required
@admin_required
def review_claim(claim_id, action):
    claim = Claim.query.get_or_404(claim_id)
    if action == 'approve':
        claim.status = 'APPROVED'
        claim.found_item.status = 'RETURNED'

        user_lost = LostItem.query.filter_by(user_id=claim.claimant_id, status='POSSIBLE MATCH').first()
        if user_lost:
            user_lost.status = 'RECOVERED'

        next_rec = (db.session.query(db.func.max(RecoveryRecord.id)).scalar() or 0) + 1
        pass_code = f"NUST-REC-2026-{next_rec:04d}"
        record = RecoveryRecord(
            pass_code=pass_code,
            claim_id=claim.id,
            found_item_id=claim.found_item_id,
            claimant_id=claim.claimant_id,
            approved_by_id=current_user.id,
            handover_location=claim.found_item.custody
        )
        db.session.add(record)
        db.session.flush()

        pass_url = url_for('collection_pass', recovery_id=record.id)
        msg_text = (
            f"Claim APPROVED for {claim.found_item.report_code} ({claim.found_item.item_name})! "
            f"Collection Pass: {pass_code}. Present your Student ID at {claim.found_item.custody}."
        )
        db.session.add(Notification(
            user_id=claim.claimant_id,
            message=msg_text,
            link_url=pass_url,
            link_label="View Collection Pass"
        ))
        send_email_alert(
            claim.claimant.email,
            f"NUST Lost & Found: Claim Approved ({pass_code})",
            f"Hello {claim.claimant.full_name},\n\n{msg_text}\n\nRegards,\nNUST Campus Security"
        )
        flash(f'Claim approved! Official Collection Pass {pass_code} issued.', 'success')

    elif action == 'reject':
        claim.status = 'REJECTED'
        claim.found_item.status = 'FOUND'
        db.session.add(Notification(
            user_id=claim.claimant_id,
            message=f"Claim REJECTED for {claim.found_item.report_code}. Verification details did not match."
        ))
        flash('Claim rejected.', 'warning')

    db.session.commit()
    return redirect(url_for('admin_dashboard'))

@app.route('/admin/delete/<item_type>/<int:item_id>', methods=['POST'])
@login_required
@admin_required
def delete_report(item_type, item_id):
    if item_type == 'lost':
        item = LostItem.query.get_or_404(item_id)
    elif item_type == 'found':
        item = FoundItem.query.get_or_404(item_id)
    else:
        abort(400)

    if item.image_filename:
        img_path = os.path.join(app.config['UPLOAD_FOLDER'], item.image_filename)
        if os.path.exists(img_path):
            os.remove(img_path)

    code = item.report_code
    db.session.delete(item)
    db.session.commit()
    flash(f'Report {code} permanently removed by Admin.', 'info')
    return redirect(url_for('admin_dashboard'))

def seed_admin():
    if not User.query.filter_by(role='ADMIN').first():
        admin = User(
            reg_number='ADMIN-001',
            full_name='NUST Campus Security',
            department='Security & Safety Department',
            email='security@nust.ac.zw',
            phone='+263 29 2282842',
            role='ADMIN',
            is_verified=True
        )
        admin.set_password('NustAdmin@2026')
        db.session.add(admin)
        db.session.commit()

if __name__ == '__main__':
    with app.app_context():
        db.create_all()
        seed_admin()
    app.run(debug=True)
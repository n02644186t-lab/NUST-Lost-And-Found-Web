from datetime import datetime
from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()

class User(UserMixin, db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    reg_number = db.Column(db.String(20), unique=True, nullable=False)
    full_name = db.Column(db.String(100), nullable=False)
    department = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    phone = db.Column(db.String(20), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default='STUDENT')  # STUDENT, STAFF, ADMIN
    is_verified = db.Column(db.Boolean, default=False)
    otp_code = db.Column(db.String(6), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    lost_items = db.relationship('LostItem', backref='reporter', lazy=True)
    found_items = db.relationship('FoundItem', backref='finder', lazy=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)
    
class LostItem(db.Model):
    __tablename__ = 'lost_items'
    id = db.Column(db.Integer, primary_key=True)
    report_code = db.Column(db.String(20), unique=True, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    category = db.Column(db.String(50), nullable=False)
    item_name = db.Column(db.String(100), nullable=False)
    brand = db.Column(db.String(50), default='Unknown')
    model = db.Column(db.String(50), default='Unknown')
    colour = db.Column(db.String(30), default='Unknown')
    location = db.Column(db.String(100), nullable=False)
    date_lost = db.Column(db.String(20), nullable=False)
    specifications = db.Column(db.Text, nullable=True)
    identification_marks = db.Column(db.Text, nullable=False)
    image_filename = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(30), default='LOST')  # LOST, POSSIBLE MATCH, RECOVERED
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class FoundItem(db.Model):
    __tablename__ = 'found_items'
    id = db.Column(db.Integer, primary_key=True)
    report_code = db.Column(db.String(20), unique=True, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    category = db.Column(db.String(50), nullable=False)
    item_name = db.Column(db.String(100), nullable=False)
    brand = db.Column(db.String(50), default='Unknown')
    model = db.Column(db.String(50), default='Unknown')
    colour = db.Column(db.String(30), default='Unknown')
    location = db.Column(db.String(100), nullable=False)
    date_found = db.Column(db.String(20), nullable=False)
    specifications = db.Column(db.Text, nullable=True)
    identification_marks = db.Column(db.Text, nullable=False)  # Hidden from public browse
    custody = db.Column(db.String(50), default='At NUST Main Security Office')
    image_filename = db.Column(db.String(255), nullable=True)
    status = db.Column(db.String(30), default='FOUND')  # FOUND, POSSIBLE MATCH, UNDER CLAIM, RETURNED
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class Claim(db.Model):
    __tablename__ = 'claims'
    id = db.Column(db.Integer, primary_key=True)
    found_item_id = db.Column(db.Integer, db.ForeignKey('found_items.id'), nullable=False)
    lost_item_id = db.Column(db.Integer, db.ForeignKey('lost_items.id'), nullable=True)
    claimant_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    provided_marks = db.Column(db.Text, nullable=False)
    additional_proof = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), default='PENDING')  # PENDING, APPROVED, REJECTED
    admin_notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    found_item = db.relationship('FoundItem', backref=db.backref('claims', cascade='all, delete-orphan'))
    claimant = db.relationship('User', backref='claims')
    recovery_record = db.relationship('RecoveryRecord', backref='claim', uselist=False, cascade='all, delete-orphan')


class RecoveryRecord(db.Model):
    __tablename__ = 'recovery_records'
    id = db.Column(db.Integer, primary_key=True)
    pass_code = db.Column(db.String(25), unique=True, nullable=False)  # e.g., NUST-REC-2026-0001
    claim_id = db.Column(db.Integer, db.ForeignKey('claims.id'), unique=True, nullable=False)
    found_item_id = db.Column(db.Integer, db.ForeignKey('found_items.id'), nullable=False)
    claimant_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    approved_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    handover_location = db.Column(db.String(100), nullable=False)
    released_at = db.Column(db.DateTime, default=datetime.utcnow)

    found_item = db.relationship('FoundItem')
    claimant = db.relationship('User', foreign_keys=[claimant_id])
    approved_by = db.relationship('User', foreign_keys=[approved_by_id])


class Notification(db.Model):
    __tablename__ = 'notifications'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    message = db.Column(db.Text, nullable=False)
    link_url = db.Column(db.String(255), nullable=True)       # Direct action link (Claim or Collection Pass)
    link_label = db.Column(db.String(50), nullable=True)      # Button text (e.g., "Verify & Claim Now")
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
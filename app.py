from datetime import datetime, timedelta, timezone
from functools import wraps
import hashlib
import json
import os
import time
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

app = Flask(__name__)

# Normalize database URL for SQLAlchemy 2.x
db_url = os.environ.get("DATABASE_URL")
if db_url and db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = db_url or "sqlite:///local_backup.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

# Session configuration: strict 20-minute login session
SESSION_DURATION_SECONDS = 20 * 60
secret_seed = (
    os.environ.get("SECRET_KEY")
    or os.environ.get("DATABASE_URL")
    or "trane-etc-india-fte-local-session-key"
)
app.config["SECRET_KEY"] = hashlib.sha256(secret_seed.encode("utf-8")).hexdigest()
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(seconds=SESSION_DURATION_SECONDS)
app.config["SESSION_REFRESH_EACH_REQUEST"] = False
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

db = SQLAlchemy(app)


class User(db.Model):
    """Registered dashboard user account."""

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(150), nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "email": self.email,
        }


class ProjectAgreement(db.Model):
    """Persistent project agreement with serialized discipline allocations and NRC spread."""

    __tablename__ = "project_agreements"

    id = db.Column(db.String(100), primary_key=True)  # PA-Number e.g., "PA-01"
    pa_type = db.Column(db.String(50), nullable=False)  # "Own" or "Others"
    pa_owner = db.Column(db.String(255), nullable=True)
    name = db.Column(db.String(255), nullable=False)
    year = db.Column(db.String(10), nullable=False)
    rate = db.Column(db.Float, default=95.0)
    fte = db.Column(db.Float, default=0.0)
    total_nrc_k = db.Column(db.Float, default=0.0)
    resource_cost_k = db.Column(db.Float, default=0.0)
    total_cost_k = db.Column(db.Float, default=0.0)

    # Serialized JSON structures for hierarchical allocations & monthly spreads
    discipline_allocations_json = db.Column(db.Text, nullable=True)
    nrc_spread_json = db.Column(db.Text, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "paType": self.pa_type,
            "paOwner": self.pa_owner,
            "name": self.name,
            "year": self.year,
            "rate": self.rate,
            "fte": self.fte,
            "totalNrcK": self.total_nrc_k,
            "resourceCostK": self.resource_cost_k,
            "totalCostK": self.total_cost_k,
            "disciplineAllocations": (
                json.loads(self.discipline_allocations_json)
                if self.discipline_allocations_json
                else []
            ),
            "nrcSpread": (
                json.loads(self.nrc_spread_json)
                if self.nrc_spread_json
                else [0.0] * 12
            ),
        }


class GlobalRate(db.Model):
    """Annual billing rate configuration keyed by year."""

    __tablename__ = "global_rates"

    year = db.Column(db.String(10), primary_key=True)
    rate = db.Column(db.Float, nullable=False, default=95.0)


class TeamHeadcount(db.Model):
    """Monthly team headcount array (12 months) keyed by year."""

    __tablename__ = "team_headcounts"

    year = db.Column(db.String(10), primary_key=True)
    monthly_headcount = db.Column(db.Text, nullable=False)  # JSON array of 12 numbers


with app.app_context():
    db.create_all()


def get_active_session_user():
    """Return (user, remaining_seconds, was_expired) for the current Flask session."""
    user_id = session.get("user_id")
    login_at = session.get("login_at")
    if not user_id or login_at is None:
        return None, 0, False

    elapsed = time.time() - float(login_at)
    if elapsed >= SESSION_DURATION_SECONDS:
        session.clear()
        return None, 0, True

    user = db.session.get(User, user_id)
    if not user:
        session.clear()
        return None, 0, False

    remaining = max(0, int(SESSION_DURATION_SECONDS - elapsed))
    return user, remaining, False


def start_user_session(user):
    """Create a fresh 20-minute authenticated session for the given user."""
    session.clear()
    session.permanent = True
    session["user_id"] = user.id
    session["user_name"] = user.name
    session["user_email"] = user.email
    session["login_at"] = time.time()


def login_required(fn):
    """Require an active non-expired session; redirect HTML routes or return 401 for APIs."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        user, _, expired = get_active_session_user()
        if not user:
            if request.path.startswith("/api/"):
                return (
                    jsonify(
                        {
                            "error": "Session expired. Please sign in again."
                            if expired
                            else "Authentication required.",
                            "expired": expired,
                        }
                    ),
                    401,
                )
            if expired:
                return redirect(url_for("login_page", expired="1"))
            return redirect(url_for("login_page"))
        return fn(*args, **kwargs)

    return wrapper


@app.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "GET":
        user, _, _ = get_active_session_user()
        if user:
            return redirect(url_for("index"))
        expired = request.args.get("expired") == "1"
        created = request.args.get("created") == "1"
        prefill_email = request.args.get("email", "")
        return render_template(
            "login.html",
            mode="login",
            expired=expired,
            created=created,
            prefill_email=prefill_email,
            error=None,
        )

    identifier = (request.form.get("identifier") or "").strip()
    password = request.form.get("password") or ""

    if not identifier or not password:
        return render_template(
            "login.html",
            mode="login",
            expired=False,
            created=False,
            prefill_email=identifier,
            error="Please enter your Name or Email and Password.",
        ), 400

    # Match by exact email (case-insensitive) first, or unique name (case-insensitive)
    lowered = identifier.lower()
    user = User.query.filter(db.func.lower(User.email) == lowered).first()
    if not user:
        name_matches = User.query.filter(db.func.lower(User.name) == lowered).all()
        if len(name_matches) == 1:
            user = name_matches[0]
        elif len(name_matches) > 1:
            return render_template(
                "login.html",
                mode="login",
                expired=False,
                created=False,
                prefill_email=identifier,
                error="Multiple accounts share that name. Please sign in with your Email address.",
            ), 400

    if not user or not check_password_hash(user.password_hash, password):
        return render_template(
            "login.html",
            mode="login",
            expired=False,
            created=False,
            prefill_email=identifier,
            error="Invalid Name/Email or Password.",
        ), 401

    start_user_session(user)
    return redirect(url_for("index"))


@app.route("/signup", methods=["GET", "POST"])
def signup_page():
    if request.method == "GET":
        user, _, _ = get_active_session_user()
        if user:
            return redirect(url_for("index"))
        return render_template(
            "login.html",
            mode="signup",
            expired=False,
            created=False,
            prefill_email="",
            error=None,
        )

    name = (request.form.get("name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    password = request.form.get("password") or ""
    confirm_password = request.form.get("confirm_password") or ""

    if not name or not email or not password:
        return render_template(
            "login.html",
            mode="signup",
            expired=False,
            created=False,
            prefill_email=email,
            prefill_name=name,
            error="Name, Email, and Password are all required.",
        ), 400

    if "@" not in email or "." not in email.split("@")[-1]:
        return render_template(
            "login.html",
            mode="signup",
            expired=False,
            created=False,
            prefill_email=email,
            prefill_name=name,
            error="Please enter a valid Email address.",
        ), 400

    if len(password) < 6:
        return render_template(
            "login.html",
            mode="signup",
            expired=False,
            created=False,
            prefill_email=email,
            prefill_name=name,
            error="Password must be at least 6 characters.",
        ), 400

    if password != confirm_password:
        return render_template(
            "login.html",
            mode="signup",
            expired=False,
            created=False,
            prefill_email=email,
            prefill_name=name,
            error="Passwords do not match.",
        ), 400

    existing = User.query.filter(db.func.lower(User.email) == email).first()
    if existing:
        return render_template(
            "login.html",
            mode="signup",
            expired=False,
            created=False,
            prefill_email=email,
            prefill_name=name,
            error="An account with that Email already exists. Please sign in.",
        ), 409

    new_user = User(
        name=name,
        email=email,
        password_hash=generate_password_hash(password),
    )
    db.session.add(new_user)
    db.session.commit()

    # Log the newly created account into a fresh 20-minute session and open the dashboard
    start_user_session(new_user)
    return redirect(url_for("index"))


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    return redirect(url_for("login_page"))


@app.route("/api/session", methods=["GET"])
@login_required
def get_session_status():
    user, remaining, _ = get_active_session_user()
    return jsonify(
        {
            "user": user.to_dict(),
            "remainingSeconds": remaining,
            "sessionDurationSeconds": SESSION_DURATION_SECONDS,
        }
    )


@app.route("/")
@login_required
def index():
    return render_template("index.html")


@app.route("/api/portfolio", methods=["GET"])
@login_required
def get_portfolio():
    user, remaining, _ = get_active_session_user()
    agreements = ProjectAgreement.query.all()
    rates = GlobalRate.query.all()
    headcounts = TeamHeadcount.query.all()

    return jsonify(
        {
            "projects": [a.to_dict() for a in agreements],
            "globalRates": {r.year: r.rate for r in rates},
            "teamHeadcountByYear": {
                h.year: json.loads(h.monthly_headcount) for h in headcounts
            },
            "user": user.to_dict(),
            "remainingSeconds": remaining,
        }
    )


@app.route("/api/agreements", methods=["POST"])
@login_required
def upsert_agreement():
    data = request.get_json(force=True)
    pa_id = data.get("id")
    if not pa_id:
        return jsonify({"error": "Missing PA ID"}), 400

    agreement = db.session.get(ProjectAgreement, pa_id)
    if not agreement:
        agreement = ProjectAgreement(id=pa_id)
        db.session.add(agreement)

    agreement.pa_type = data.get("paType", "Own")
    agreement.pa_owner = data.get("paOwner", "")
    agreement.name = data.get("name", "")
    agreement.year = str(data.get("year", "2026"))
    agreement.rate = float(data.get("rate", 95.0))
    agreement.fte = float(data.get("fte", 0.0))
    agreement.total_nrc_k = float(data.get("totalNrcK", 0.0))
    agreement.resource_cost_k = float(data.get("resourceCostK", 0.0))
    agreement.total_cost_k = float(data.get("totalCostK", 0.0))
    agreement.discipline_allocations_json = json.dumps(
        data.get("disciplineAllocations", [])
    )
    agreement.nrc_spread_json = json.dumps(data.get("nrcSpread", [0.0] * 12))

    db.session.commit()
    return jsonify({"status": "success", "id": pa_id})


@app.route("/api/agreements/<pa_id>", methods=["DELETE"])
@login_required
def remove_agreement(pa_id):
    agreement = db.session.get(ProjectAgreement, pa_id)
    if agreement:
        db.session.delete(agreement)
        db.session.commit()
        return jsonify({"status": "deleted", "id": pa_id})
    return jsonify({"error": "Not found"}), 404


@app.route("/api/rates", methods=["POST"])
@login_required
def upsert_rate():
    data = request.get_json(force=True)
    year = data.get("year")
    if year is None or str(year).strip() == "":
        return jsonify({"error": "Missing year"}), 400
    year = str(year)
    rate_val = float(data.get("rate", 95.0))

    rate_entry = db.session.get(GlobalRate, year)
    if not rate_entry:
        rate_entry = GlobalRate(year=year)
        db.session.add(rate_entry)

    rate_entry.rate = rate_val
    db.session.commit()
    return jsonify({"status": "success", "year": year, "rate": rate_val})


@app.route("/api/rates/<year>", methods=["DELETE"])
@login_required
def remove_rate(year):
    rate_entry = db.session.get(GlobalRate, str(year))
    if rate_entry:
        db.session.delete(rate_entry)
        db.session.commit()
        return jsonify({"status": "deleted", "year": str(year)})
    return jsonify({"error": "Not found"}), 404


@app.route("/api/headcounts", methods=["POST"])
@login_required
def upsert_headcount():
    data = request.get_json(force=True)
    year = data.get("year")
    if year is None or str(year).strip() == "":
        return jsonify({"error": "Missing year"}), 400
    year = str(year)
    arr = data.get("monthly_headcount", [0.0] * 12)

    hc_entry = db.session.get(TeamHeadcount, year)
    if not hc_entry:
        hc_entry = TeamHeadcount(year=year)
        db.session.add(hc_entry)

    hc_entry.monthly_headcount = json.dumps(arr)
    db.session.commit()
    return jsonify({"status": "success", "year": year})


@app.route("/api/headcounts/<year>", methods=["DELETE"])
@login_required
def remove_headcount(year):
    hc_entry = db.session.get(TeamHeadcount, str(year))
    if hc_entry:
        db.session.delete(hc_entry)
        db.session.commit()
        return jsonify({"status": "deleted", "year": str(year)})
    return jsonify({"error": "Not found"}), 404


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)

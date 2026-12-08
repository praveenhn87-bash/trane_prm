import json
import os
from flask import Flask, jsonify, render_template, request
from flask_sqlalchemy import SQLAlchemy

app = Flask(__name__)

# Normalize database URL for SQLAlchemy 2.x
db_url = os.environ.get("DATABASE_URL")
if db_url and db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)

app.config["SQLALCHEMY_DATABASE_URI"] = db_url or "sqlite:///local_backup.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)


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


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/portfolio", methods=["GET"])
def get_portfolio():
    agreements = ProjectAgreement.query.all()
    rates = GlobalRate.query.all()
    headcounts = TeamHeadcount.query.all()

    return jsonify({
        "projects": [a.to_dict() for a in agreements],
        "globalRates": {r.year: r.rate for r in rates},
        "teamHeadcountByYear": {
            h.year: json.loads(h.monthly_headcount) for h in headcounts
        },
    })


@app.route("/api/agreements", methods=["POST"])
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
def remove_agreement(pa_id):
    agreement = db.session.get(ProjectAgreement, pa_id)
    if agreement:
        db.session.delete(agreement)
        db.session.commit()
        return jsonify({"status": "deleted", "id": pa_id})
    return jsonify({"error": "Not found"}), 404


@app.route("/api/rates", methods=["POST"])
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
def remove_rate(year):
    rate_entry = db.session.get(GlobalRate, str(year))
    if rate_entry:
        db.session.delete(rate_entry)
        db.session.commit()
        return jsonify({"status": "deleted", "year": str(year)})
    return jsonify({"error": "Not found"}), 404


@app.route("/api/headcounts", methods=["POST"])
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
def remove_headcount(year):
    hc_entry = db.session.get(TeamHeadcount, str(year))
    if hc_entry:
        db.session.delete(hc_entry)
        db.session.commit()
        return jsonify({"status": "deleted", "year": str(year)})
    return jsonify({"error": "Not found"}), 404


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)

import io
import os
from functools import wraps

from flask import (Flask, render_template, request, redirect, url_for,
                   session, flash, send_file)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

from database import query, init_db
import recommendation as rec

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "change-this-secret-key")
IMAGE_DIR = os.path.join(app.root_path, "static", "images")
ALLOWED_IMAGES = {"png", "jpg", "jpeg", "svg", "webp"}

PRODUCT_SQL = """SELECT p.*, c.name AS category_name, c.slug AS category_slug
                 FROM products p JOIN categories c ON p.category_id = c.id"""


@app.template_filter("inr")
def inr(value):
    return "₹{:,.0f}".format(float(value or 0))


@app.template_filter("pct")
def pct(value):
    return "{:.1f}%".format(float(value or 0) * 100)


# ------------------------------------------------------------------ helpers
def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)
    return wrapper


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if "admin_id" not in session:
            flash("Please log in as admin.", "warning")
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)
    return wrapper


def get_categories():
    return query("SELECT * FROM categories ORDER BY id")


def safe_next(target):
    return target if target and target.startswith("/") and not target.startswith("//") else None


def parse_ids():
    """Product ids chosen for comparison (max 3, no duplicates)."""
    ids = []
    for value in request.values.getlist("ids"):
        if value.isdigit() and int(value) not in ids:
            ids.append(int(value))
    return ids[:3]


def get_products_by_ids(ids):
    if not ids:
        return []
    marks = ",".join(["%s"] * len(ids))
    rows = query(f"{PRODUCT_SQL} WHERE p.id IN ({marks})", tuple(ids))
    order = {pid: i for i, pid in enumerate(ids)}
    return sorted(rows, key=lambda r: order[r["id"]])


def comparison_scores(products, req_id):
    """Use consultation scores when they exist, otherwise a balanced TOPSIS score."""
    scores, label = {}, "Comparison score"
    if req_id and session.get("user_id"):
        rows = query("""SELECT rc.product_id, rc.hybrid_score FROM recommendations rc
                        JOIN requirements r ON r.id = rc.requirement_id
                        WHERE rc.requirement_id=%s AND r.user_id=%s""", (req_id, session["user_id"]))
        scores = {r["product_id"]: float(r["hybrid_score"]) for r in rows}
    if scores and all(p["id"] in scores for p in products):
        return scores, "Recommendation score"
    return rec.quick_scores(products), "Comparison score (balanced weights)"


# ------------------------------------------------------------------ public pages
@app.route("/")
def index():
    featured = query(f"{PRODUCT_SQL} ORDER BY p.performance DESC, p.id LIMIT 6")
    return render_template("index.html", categories=get_categories(), featured=featured)


@app.route("/categories")
def categories():
    cats = query("""SELECT c.*, COUNT(p.id) AS total FROM categories c
                    LEFT JOIN products p ON p.category_id = c.id GROUP BY c.id ORDER BY c.id""")
    return render_template("categories.html", categories=cats)


@app.route("/products")
def products():
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "")
    brand = request.args.get("brand", "")
    min_price = request.args.get("min_price", "")
    max_price = request.args.get("max_price", "")
    sort = request.args.get("sort", "name")

    sql, params = PRODUCT_SQL + " WHERE 1=1", []
    if q:
        sql += " AND (p.name LIKE %s OR p.brand LIKE %s OR p.specs LIKE %s)"
        params += [f"%{q}%"] * 3
    if category.isdigit():
        sql += " AND p.category_id=%s"
        params.append(int(category))
    if brand:
        sql += " AND p.brand=%s"
        params.append(brand)
    try:
        if min_price:
            sql += " AND p.price>=%s"
            params.append(float(min_price))
        if max_price:
            sql += " AND p.price<=%s"
            params.append(float(max_price))
    except ValueError:
        flash("Price filters must be numbers.", "warning")
    order = {"price_asc": "p.price ASC", "price_desc": "p.price DESC",
             "performance": "p.performance DESC"}.get(sort, "p.name ASC")
    items = query(sql + " ORDER BY " + order, tuple(params))
    brands = [r["brand"] for r in query("SELECT DISTINCT brand FROM products ORDER BY brand")]
    return render_template("products.html", products=items, categories=get_categories(),
                           brands=brands, f=request.args)


@app.route("/product/<int:pid>")
def product_detail(pid):
    product = query(PRODUCT_SQL + " WHERE p.id=%s", (pid,), one=True)
    if not product:
        flash("Product not found.", "danger")
        return redirect(url_for("products"))
    similar = query(PRODUCT_SQL + " WHERE p.category_id=%s AND p.id<>%s ORDER BY ABS(p.price-%s) LIMIT 3",
                    (product["category_id"], pid, product["price"]))
    return render_template("product_detail.html", p=product, similar=similar)


# ------------------------------------------------------------------ users
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not name or "@" not in email:
            flash("Enter your name and a valid email address.", "danger")
        elif len(password) < 6:
            flash("Password must have at least 6 characters.", "danger")
        elif password != request.form.get("confirm", ""):
            flash("Passwords do not match.", "danger")
        elif query("SELECT id FROM users WHERE email=%s", (email,), one=True):
            flash("This email is already registered. Please log in.", "warning")
        else:
            query("INSERT INTO users (name, email, password_hash) VALUES (%s,%s,%s)",
                  (name, email, generate_password_hash(password)), commit=True)
            flash("Account created. You can log in now.", "success")
            return redirect(url_for("login"))
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = query("SELECT * FROM users WHERE email=%s", (email,), one=True)
        if user and check_password_hash(user["password_hash"], request.form.get("password", "")):
            session.pop("admin_id", None)
            session["user_id"], session["user_name"] = user["id"], user["name"]
            flash(f"Welcome back, {user['name']}.", "success")
            return redirect(safe_next(request.args.get("next")) or url_for("dashboard"))
        flash("Incorrect email or password.", "danger")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.pop("user_id", None)
    session.pop("user_name", None)
    flash("You have been logged out.", "info")
    return redirect(url_for("index"))


@app.route("/dashboard")
@login_required
def dashboard():
    uid = session["user_id"]
    reqs = query("""SELECT r.*, c.name AS category_name,
                    (SELECT COUNT(*) FROM recommendations rc WHERE rc.requirement_id=r.id) AS results
                    FROM requirements r JOIN categories c ON c.id=r.category_id
                    WHERE r.user_id=%s ORDER BY r.id DESC LIMIT 8""", (uid,))
    saved = query("""SELECT cm.*, a.name AS n1, b.name AS n2, d.name AS n3
                     FROM comparisons cm
                     JOIN products a ON a.id=cm.product1_id
                     JOIN products b ON b.id=cm.product2_id
                     LEFT JOIN products d ON d.id=cm.product3_id
                     WHERE cm.user_id=%s ORDER BY cm.id DESC LIMIT 8""", (uid,))
    return render_template("dashboard.html", reqs=reqs, saved=saved)


# ------------------------------------------------------------------ consultation + recommendation
@app.route("/consult", methods=["GET", "POST"])
@login_required
def consult():
    if request.method == "POST":
        try:
            category_id = int(request.form["category_id"])
            budget = float(request.form["budget"])
            quantity = int(request.form["quantity"])
            if budget <= 0 or quantity < 1:
                raise ValueError
            ratings = [min(9, max(1, int(request.form.get(f"w_{c}", 5)))) for c in rec.COLUMNS]
        except (ValueError, KeyError):
            flash("Enter a valid category, budget (> 0) and quantity (at least 1).", "danger")
            return render_template("consult.html", categories=get_categories(), f=request.form,
                                   brands=[], labels=rec.LABELS, cols=rec.COLUMNS)
        brand = request.form.get("preferred_brand", "").strip()
        specs = request.form.get("required_specs", "").strip()

        req_id = query("""INSERT INTO requirements (user_id, category_id, budget, quantity, preferred_brand,
                          required_specs, w_price, w_performance, w_reliability, w_energy, w_warranty)
                          VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                       (session["user_id"], category_id, budget, quantity, brand, specs, *ratings), commit=True)

        candidates = query(PRODUCT_SQL + " WHERE p.category_id=%s", (category_id,))
        for r in rec.recommend(candidates, budget, quantity, brand, specs, ratings):
            query("""INSERT INTO recommendations (requirement_id, product_id, topsis_score, cosine_score,
                     hybrid_score, rank_position, matched_specs, reason) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                  (req_id, r["product_id"], r["topsis"], r["cosine"], r["hybrid"], r["rank"],
                   r["matched"], r["reason"]), commit=True)
        return redirect(url_for("results", req_id=req_id))

    brands = [r["brand"] for r in query("SELECT DISTINCT brand FROM products ORDER BY brand")]
    return render_template("consult.html", categories=get_categories(), brands=brands, f=request.args,
                           labels=rec.LABELS, cols=rec.COLUMNS)


@app.route("/results/<int:req_id>")
@login_required
def results(req_id):
    req = query("""SELECT r.*, c.name AS category_name FROM requirements r
                   JOIN categories c ON c.id=r.category_id WHERE r.id=%s AND r.user_id=%s""",
                (req_id, session["user_id"]), one=True)
    if not req:
        flash("Requirement not found.", "danger")
        return redirect(url_for("dashboard"))
    recs = query("""SELECT rc.topsis_score, rc.cosine_score, rc.hybrid_score, rc.rank_position,
                    rc.matched_specs, rc.reason, p.*, c.name AS category_name, c.slug AS category_slug
                    FROM recommendations rc JOIN products p ON p.id=rc.product_id
                    JOIN categories c ON c.id=p.category_id
                    WHERE rc.requirement_id=%s ORDER BY rc.rank_position""", (req_id,))
    ratings = [req["w_price"], req["w_performance"], req["w_reliability"], req["w_energy"], req["w_warranty"]]
    weights, cr = rec.ahp_weights(ratings)
    return render_template("results.html", req=req, recs=recs, weights=zip(rec.LABELS, weights),
                           cr=cr, per_unit=float(req["budget"]) / req["quantity"])


# ------------------------------------------------------------------ comparison
@app.route("/compare")
def compare():
    ids = parse_ids()
    if len(ids) < 2:
        flash("Select 2 or 3 products to compare.", "warning")
        return redirect(url_for("products"))
    items = get_products_by_ids(ids)
    req_id = request.values.get("req", type=int)
    scores, label = comparison_scores(items, req_id)
    best = max(items, key=lambda p: scores[p["id"]])
    return render_template("compare.html", items=items, scores=scores, score_label=label, best=best,
                           req_id=req_id, ids=ids)


@app.route("/compare/save", methods=["POST"])
@login_required
def compare_save():
    ids = parse_ids()
    if len(ids) < 2:
        flash("Select at least 2 products to save.", "warning")
        return redirect(url_for("products"))
    padded = ids + [None] * (3 - len(ids))
    query("INSERT INTO comparisons (user_id, product1_id, product2_id, product3_id) VALUES (%s,%s,%s,%s)",
          (session["user_id"], *padded), commit=True)
    flash("Comparison saved to your dashboard.", "success")
    return redirect(url_for("compare", ids=ids, req=request.form.get("req", type=int)))


@app.route("/compare/pdf")
def compare_pdf():
    ids = parse_ids()
    if len(ids) < 2:
        flash("Select 2 or 3 products to compare.", "warning")
        return redirect(url_for("products"))
    items = get_products_by_ids(ids)
    scores, label = comparison_scores(items, request.args.get("req", type=int))
    best = max(items, key=lambda p: scores[p["id"]])

    styles = getSampleStyleSheet()
    cell = ParagraphStyle("cell", parent=styles["BodyText"], fontSize=8.5, leading=11)
    head = ParagraphStyle("head", parent=cell, textColor=colors.white, fontName="Helvetica-Bold")

    def P(text, style=cell):
        return Paragraph(str(text).replace("&", "&amp;"), style)

    data = [[P("Feature", head)] + [P(p["name"], head) for p in items]]
    rows = [("Category", lambda p: p["category_name"]), ("Brand", lambda p: p["brand"]),
            ("Price", lambda p: f"Rs. {float(p['price']):,.0f}"),
            ("Warranty", lambda p: f"{p['warranty_months']} months"),
            ("Specifications", lambda p: p["specs"]),
            ("Performance (1-10)", lambda p: p["performance"]),
            ("Reliability (1-10)", lambda p: p["reliability"]),
            ("Energy efficiency (1-10)", lambda p: p["energy_efficiency"]),
            (label, lambda p: f"{scores[p['id']] * 100:.1f}%")]
    for name, fn in rows:
        data.append([P(name, ParagraphStyle("b", parent=cell, fontName="Helvetica-Bold"))] +
                    [P(fn(p)) for p in items])

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=30, rightMargin=30,
                            topMargin=30, bottomMargin=30)
    table = Table(data, colWidths=[110] + [(landscape(A4)[0] - 60 - 110) / len(items)] * len(items))
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4F8FEF")),
        ("BACKGROUND", (0, 1), (0, -1), colors.HexColor("#EAF2FF")),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#C9D6EA")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ROWBACKGROUNDS", (1, 1), (-1, -1), [colors.white, colors.HexColor("#F7F9FC")]),
    ]))
    doc.build([
        Paragraph("Intelligent Office Equipment Selection System", styles["Title"]),
        Paragraph("Product Comparison Report", styles["Heading2"]),
        Spacer(1, 10), table, Spacer(1, 14),
        Paragraph(f"<b>Best matching product:</b> {best['name']} ({best['brand']}) with a score of "
                  f"{scores[best['id']] * 100:.1f}%. Score type: {label}.", styles["BodyText"]),
    ])
    buf.seek(0)
    return send_file(buf, mimetype="application/pdf", as_attachment=True,
                     download_name="product_comparison.pdf")


# ------------------------------------------------------------------ admin
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        admin = query("SELECT * FROM admins WHERE username=%s", (request.form.get("username", "").strip(),), one=True)
        if admin and check_password_hash(admin["password_hash"], request.form.get("password", "")):
            session.pop("user_id", None)
            session.pop("user_name", None)
            session["admin_id"] = admin["id"]
            return redirect(url_for("admin_dashboard"))
        flash("Incorrect admin username or password.", "danger")
    return render_template("admin_login.html")


@app.route("/admin/logout")
def admin_logout():
    session.pop("admin_id", None)
    flash("Admin logged out.", "info")
    return redirect(url_for("index"))


@app.route("/admin")
@admin_required
def admin_dashboard():
    counts = {t: query(f"SELECT COUNT(*) AS n FROM {t}", one=True)["n"]
              for t in ("users", "products", "requirements", "comparisons")}
    per_cat = query("""SELECT c.name, COUNT(p.id) AS total FROM categories c
                       LEFT JOIN products p ON p.category_id=c.id GROUP BY c.id ORDER BY c.id""")
    recent = query("SELECT name, email, created_at FROM users ORDER BY id DESC LIMIT 5")
    return render_template("admin_dashboard.html", counts=counts, per_cat=per_cat, recent=recent)


@app.route("/admin/products")
@admin_required
def admin_products():
    q = request.args.get("q", "").strip()
    sql, params = PRODUCT_SQL, ()
    if q:
        sql += " WHERE p.name LIKE %s OR p.brand LIKE %s"
        params = (f"%{q}%", f"%{q}%")
    return render_template("admin_products.html", products=query(sql + " ORDER BY p.id DESC", params), q=q)


def read_product_form():
    f = request.form
    try:
        data = {
            "category_id": int(f["category_id"]), "name": f["name"].strip(), "brand": f["brand"].strip(),
            "price": float(f["price"]), "specs": f["specs"].strip(), "description": f.get("description", "").strip(),
            "performance": int(f["performance"]), "reliability": int(f["reliability"]),
            "energy_efficiency": int(f["energy_efficiency"]), "warranty_months": int(f["warranty_months"]),
        }
    except (ValueError, KeyError):
        return None, "Please fill every field with valid values."
    if not data["name"] or not data["brand"] or not data["specs"]:
        return None, "Name, brand and specifications are required."
    if data["price"] <= 0 or data["warranty_months"] < 0:
        return None, "Price must be above 0 and warranty cannot be negative."
    if not all(1 <= data[k] <= 10 for k in ("performance", "reliability", "energy_efficiency")):
        return None, "Ratings must be between 1 and 10."
    upload = request.files.get("image")
    if upload and upload.filename:
        ext = upload.filename.rsplit(".", 1)[-1].lower()
        if ext not in ALLOWED_IMAGES:
            return None, "Image must be png, jpg, jpeg, svg or webp."
        filename = secure_filename(upload.filename)
        upload.save(os.path.join(IMAGE_DIR, filename))
        data["image"] = filename
    return data, None


@app.route("/admin/products/add", methods=["GET", "POST"])
@admin_required
def admin_add_product():
    if request.method == "POST":
        data, error = read_product_form()
        if error:
            flash(error, "danger")
        else:
            cols = list(data)
            query(f"INSERT INTO products ({','.join(cols)}) VALUES ({','.join(['%s'] * len(cols))})",
                  tuple(data.values()), commit=True)
            flash("Product added.", "success")
            return redirect(url_for("admin_products"))
    return render_template("admin_product_form.html", p=request.form, categories=get_categories(), editing=False)


@app.route("/admin/products/<int:pid>/edit", methods=["GET", "POST"])
@admin_required
def admin_edit_product(pid):
    product = query("SELECT * FROM products WHERE id=%s", (pid,), one=True)
    if not product:
        flash("Product not found.", "danger")
        return redirect(url_for("admin_products"))
    if request.method == "POST":
        data, error = read_product_form()
        if error:
            flash(error, "danger")
            product = request.form
        else:
            sets = ",".join(f"{c}=%s" for c in data)
            query(f"UPDATE products SET {sets} WHERE id=%s", (*data.values(), pid), commit=True)
            flash("Product updated.", "success")
            return redirect(url_for("admin_products"))
    return render_template("admin_product_form.html", p=product, categories=get_categories(), editing=True)


@app.route("/admin/products/<int:pid>/delete", methods=["POST"])
@admin_required
def admin_delete_product(pid):
    query("DELETE FROM products WHERE id=%s", (pid,), commit=True)
    flash("Product deleted.", "info")
    return redirect(url_for("admin_products"))


if __name__ == "__main__":
    init_db()
    app.run(debug=True)

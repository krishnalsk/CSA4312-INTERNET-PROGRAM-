import io
import math
import os
import secrets
import threading
from datetime import datetime
from functools import wraps

from flask import (Flask, render_template, request, redirect, url_for,
                   session, flash, send_file, jsonify, abort)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer

from database import query, init_db
import recommendation as rec

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "ioes-dev-secret-change-in-production")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB upload limit

IMAGE_DIR = os.path.join(app.root_path, "static", "images")
ALLOWED_IMAGES = {"png", "jpg", "jpeg", "svg", "webp"}

PRODUCT_SQL = """SELECT p.*, c.name AS category_name, c.slug AS category_slug
                 FROM products p JOIN categories c ON p.category_id = c.id"""

_db_initialized = False
_db_lock = threading.Lock()


@app.before_request
def _ensure_db_ready():
    global _db_initialized
    if request.endpoint == "health":
        return
    if not _db_initialized:
        with _db_lock:
            if not _db_initialized:
                init_db()
                _db_initialized = True


@app.route("/health")
def health():
    try:
        init_db()
        cats = len(query("SELECT id FROM categories"))
        prods = len(query("SELECT id FROM products"))
        return jsonify({"ok": True, "categories": cats, "products": prods})
    except Exception as exc:
        return jsonify({"ok": False, "error": f"{type(exc).__name__}: {exc}"}), 500


# ------------------------------------------------------------------ template filters & CSRF
@app.template_filter("inr")
def inr(value):
    return "₹{:,.0f}".format(float(value or 0))


@app.template_filter("pct")
def pct(value):
    return "{:.1f}%".format(float(value or 0) * 100)


@app.template_filter("discount_pct")
def discount_pct(p):
    mrp = float(p.get("mrp") or 0)
    price = float(p.get("price") or 0)
    if mrp > price > 0:
        return int(round((mrp - price) / mrp * 100))
    return 0


def generate_csrf_token():
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_hex(32)
    return session["_csrf_token"]


app.jinja_env.globals["csrf_token"] = generate_csrf_token


@app.before_request
def csrf_protect():
    if request.method == "POST":
        expected = session.get("_csrf_token")
        provided = request.form.get("csrf_token") or request.headers.get("X-CSRFToken")
        if not expected or not provided or not secrets.compare_digest(expected, provided):
            abort(403, description="Invalid or missing CSRF token.")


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
    return query("""SELECT c.*, COUNT(p.id) AS total FROM categories c
                    LEFT JOIN products p ON p.category_id = c.id
                    GROUP BY c.id ORDER BY c.id""")


def safe_next(target):
    return target if target and target.startswith("/") and not target.startswith("//") else None


def get_cart_map():
    """Return {product_id: qty} from DB if logged in, else from session."""
    if session.get("user_id"):
        rows = query("SELECT product_id, quantity FROM cart_items WHERE user_id=%s",
                     (session["user_id"],))
        return {int(r["product_id"]): int(r["quantity"]) for r in rows}
    raw = session.get("cart", {})
    return {int(k): int(v) for k, v in raw.items() if str(k).isdigit() and int(v) > 0}


def get_wishlist_ids():
    if session.get("user_id"):
        rows = query("SELECT product_id FROM wishlist_items WHERE user_id=%s",
                     (session["user_id"],))
        return {int(r["product_id"]) for r in rows}
    return {int(x) for x in session.get("wishlist", []) if str(x).isdigit()}


def merge_guest_state(user_id):
    """Merge guest session cart & wishlist into MySQL on login."""
    for pid_str, qty in session.pop("cart", {}).items():
        if str(pid_str).isdigit() and int(qty) > 0:
            pid = int(pid_str)
            if query("SELECT id FROM products WHERE id=%s", (pid,), one=True):
                query("""INSERT INTO cart_items (user_id, product_id, quantity)
                         VALUES (%s,%s,%s)
                         ON DUPLICATE KEY UPDATE quantity = quantity + VALUES(quantity)""",
                      (user_id, pid, int(qty)), commit=True)
    for pid in session.pop("wishlist", []):
        if str(pid).isdigit():
            pid = int(pid)
            if query("SELECT id FROM products WHERE id=%s", (pid,), one=True):
                query("""INSERT IGNORE INTO wishlist_items (user_id, product_id)
                         VALUES (%s,%s)""", (user_id, pid), commit=True)


@app.context_processor
def inject_nav_data():
    cart_map = get_cart_map()
    wish_ids = get_wishlist_ids()
    return {
        "nav_categories": get_categories(),
        "cart_count": sum(cart_map.values()),
        "wishlist_count": len(wish_ids),
        "wishlist_ids": wish_ids,
        "delivery_pincode": session.get("pincode", "600001"),
    }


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
                        WHERE rc.requirement_id=%s AND r.user_id=%s""",
                     (req_id, session["user_id"]))
        scores = {r["product_id"]: float(r["hybrid_score"]) for r in rows}
    if scores and all(p["id"] in scores for p in products):
        return scores, "Recommendation score"
    return rec.quick_scores(products), "Comparison score (balanced weights)"


def valid_image_bytes(stream, ext):
    header = stream.read(512)
    stream.seek(0)
    if ext == "png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in ("jpg", "jpeg"):
        return header.startswith(b"\xff\xd8\xff")
    if ext == "webp":
        return header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    if ext == "svg":
        return b"<svg" in header.lower()
    return False


# ------------------------------------------------------------------ public pages
@app.route("/")
def index():
    cats = get_categories()
    bestsellers = query(f"{PRODUCT_SQL} WHERE p.is_bestseller=1 ORDER BY p.rating DESC, p.review_count DESC LIMIT 8")
    trending = query(f"{PRODUCT_SQL} WHERE p.is_trending=1 ORDER BY p.performance DESC, p.review_count DESC LIMIT 8")
    deals = query(
        f"""{PRODUCT_SQL} WHERE p.mrp IS NOT NULL AND p.mrp > p.price
            ORDER BY ((p.mrp - p.price) / p.mrp) DESC, p.rating DESC LIMIT 8"""
    )

    # Recommended for You: user's latest consultation if available, else balanced AHP+TOPSIS
    recommended = []
    rec_source = "Balanced AHP + TOPSIS Match"
    if session.get("user_id"):
        latest_req = query(
            "SELECT id FROM requirements WHERE user_id=%s ORDER BY id DESC LIMIT 1",
            (session["user_id"],), one=True
        )
        if latest_req:
            recommended = query(
                """SELECT p.*, c.name AS category_name, c.slug AS category_slug,
                          rc.hybrid_score AS rec_score
                   FROM recommendations rc
                   JOIN products p ON p.id = rc.product_id
                   JOIN categories c ON c.id = p.category_id
                   WHERE rc.requirement_id=%s ORDER BY rc.rank_position LIMIT 8""",
                (latest_req["id"],),
            )
            if recommended:
                rec_source = "Based on Your Latest Consultation"

    if not recommended:
        all_prods = query(PRODUCT_SQL)
        if all_prods:
            q_scores = rec.quick_scores(all_prods)
            for p in all_prods:
                p["rec_score"] = q_scores.get(p["id"], 0.0)
            recommended = sorted(all_prods, key=lambda x: x["rec_score"], reverse=True)[:8]

    recent_ids = [int(x) for x in session.get("recently_viewed", []) if str(x).isdigit()]
    recently_viewed = get_products_by_ids(recent_ids[:8])
    brands = [r["brand"] for r in query("SELECT DISTINCT brand FROM products ORDER BY brand")]

    return render_template(
        "index.html",
        categories=cats,
        bestsellers=bestsellers,
        recommended=recommended,
        rec_source=rec_source,
        trending=trending,
        deals=deals,
        recently_viewed=recently_viewed,
        brands=brands,
    )


@app.route("/set-pincode", methods=["POST"])
def set_pincode():
    pin = request.form.get("pincode", "").strip()
    if pin.isdigit() and len(pin) == 6:
        session["pincode"] = pin
        flash(f"Delivery location updated to PIN {pin}.", "success")
    else:
        flash("Please enter a valid 6-digit Indian PIN code.", "warning")
    return redirect(safe_next(request.form.get("next")) or request.referrer or url_for("index"))


@app.route("/categories")
def categories():
    return render_template("categories.html", categories=get_categories())


@app.route("/products")
def products():
    q = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    brand = request.args.get("brand", "").strip()
    min_price = request.args.get("min_price", "").strip()
    max_price = request.args.get("max_price", "").strip()
    min_rating = request.args.get("min_rating", "").strip()
    deals_only = request.args.get("deals", "").strip()
    sort = request.args.get("sort", "popularity")
    view_mode = request.args.get("view", "grid")
    page = max(1, request.args.get("page", 1, type=int))
    per_page = 12

    where_clauses, params = ["1=1"], []
    if q:
        where_clauses.append("(p.name LIKE %s OR p.brand LIKE %s OR p.specs LIKE %s OR c.name LIKE %s)")
        params += [f"%{q}%"] * 4
    if category:
        if category.isdigit():
            where_clauses.append("p.category_id=%s")
            params.append(int(category))
        else:
            where_clauses.append("c.slug=%s")
            params.append(category)
    if brand:
        where_clauses.append("p.brand=%s")
        params.append(brand)
    try:
        if min_price:
            where_clauses.append("p.price>=%s")
            params.append(float(min_price))
        if max_price:
            where_clauses.append("p.price<=%s")
            params.append(float(max_price))
    except ValueError:
        flash("Price filters must be numbers.", "warning")
    try:
        if min_rating:
            where_clauses.append("p.rating>=%s")
            params.append(float(min_rating))
    except ValueError:
        pass
    if deals_only == "1":
        where_clauses.append("p.mrp IS NOT NULL AND p.mrp > p.price")

    where_sql = " WHERE " + " AND ".join(where_clauses)
    order_map = {
        "popularity": "p.is_bestseller DESC, p.review_count DESC, p.id ASC",
        "rating": "p.rating DESC, p.review_count DESC",
        "price_asc": "p.price ASC",
        "price_desc": "p.price DESC",
        "performance": "p.performance DESC, p.rating DESC",
        "name": "p.name ASC",
    }
    order_sql = order_map.get(sort, order_map["popularity"])

    total = query(f"SELECT COUNT(*) AS n FROM products p JOIN categories c ON p.category_id=c.id {where_sql}",
                  tuple(params), one=True)["n"]
    total_pages = max(1, math.ceil(total / per_page))
    page = min(page, total_pages)
    offset = (page - 1) * per_page

    items = query(f"{PRODUCT_SQL} {where_sql} ORDER BY {order_sql} LIMIT %s OFFSET %s",
                  tuple(params) + (per_page, offset))
    brands = [r["brand"] for r in query("SELECT DISTINCT brand FROM products ORDER BY brand")]

    return render_template(
        "products.html",
        products=items,
        categories=get_categories(),
        brands=brands,
        f=request.args,
        sort=sort,
        view_mode=view_mode,
        page=page,
        total_pages=total_pages,
        total=total,
    )


@app.route("/product/<int:pid>")
def product_detail(pid):
    product = query(PRODUCT_SQL + " WHERE p.id=%s", (pid,), one=True)
    if not product:
        flash("Product not found.", "danger")
        return redirect(url_for("products"))

    # Track recently viewed in session
    recent = [int(x) for x in session.get("recently_viewed", []) if str(x).isdigit() and int(x) != pid]
    recent.insert(0, pid)
    session["recently_viewed"] = recent[:8]

    cat_products = query(PRODUCT_SQL + " WHERE p.category_id=%s", (product["category_id"],))
    similar = query(
        PRODUCT_SQL + " WHERE p.category_id=%s AND p.id<>%s ORDER BY ABS(p.price-%s) LIMIT 4",
        (product["category_id"], pid, product["price"]),
    )
    related = query(
        PRODUCT_SQL + " WHERE p.category_id<>%s ORDER BY p.is_bestseller DESC, p.rating DESC LIMIT 4",
        (product["category_id"],),
    )
    reviews = query("SELECT * FROM reviews WHERE product_id=%s ORDER BY id DESC LIMIT 10", (pid,))
    rec_insight = rec.explain_product(product, cat_products)

    # Product image gallery (primary + category secondary view)
    gallery = [product["image"] or f"{product['category_slug']}.svg"]
    cat_svg = f"{product['category_slug']}.svg"
    if cat_svg not in gallery and os.path.exists(os.path.join(IMAGE_DIR, cat_svg)):
        gallery.append(cat_svg)

    return render_template(
        "product_detail.html",
        p=product,
        similar=similar,
        related=related,
        reviews=reviews,
        rec_insight=rec_insight,
        gallery=gallery,
    )


@app.route("/product/<int:pid>/review", methods=["POST"])
@login_required
def add_review(pid):
    product = query("SELECT id FROM products WHERE id=%s", (pid,), one=True)
    if not product:
        flash("Product not found.", "danger")
        return redirect(url_for("products"))
    try:
        rating = min(5, max(1, int(request.form.get("rating", 5))))
    except ValueError:
        rating = 5
    comment = request.form.get("comment", "").strip()
    if len(comment) < 5:
        flash("Please write at least 5 characters for your review.", "warning")
        return redirect(url_for("product_detail", pid=pid))

    query(
        "INSERT INTO reviews (product_id, user_id, reviewer_name, rating, comment) VALUES (%s,%s,%s,%s,%s)",
        (pid, session["user_id"], session["user_name"], rating, comment),
        commit=True,
    )
    stats = query("SELECT AVG(rating) AS avg_r, COUNT(*) AS cnt FROM reviews WHERE product_id=%s",
                  (pid,), one=True)
    if stats and stats["cnt"]:
        # Blend user reviews with existing baseline smoothly
        new_avg = round(float(stats["avg_r"]), 2)
        query("UPDATE products SET rating=%s, review_count=review_count+1 WHERE id=%s",
              (new_avg, pid), commit=True)
    flash("Thank you! Your review has been published.", "success")
    return redirect(url_for("product_detail", pid=pid))


# ------------------------------------------------------------------ cart & wishlist
@app.route("/cart")
def cart():
    cart_map = get_cart_map()
    items = get_products_by_ids(list(cart_map.keys()))
    subtotal = 0.0
    total_mrp = 0.0
    for item in items:
        qty = cart_map.get(item["id"], 1)
        item["qty"] = qty
        item["line_total"] = float(item["price"]) * qty
        mrp = float(item.get("mrp") or item["price"])
        total_mrp += mrp * qty
        subtotal += item["line_total"]
    shipping = 0.0 if subtotal == 0 or subtotal >= 10000 else 199.0
    grand_total = subtotal + shipping
    savings = max(0.0, total_mrp - subtotal)
    return render_template(
        "cart.html",
        items=items,
        subtotal=subtotal,
        shipping=shipping,
        grand_total=grand_total,
        savings=savings,
    )


@app.route("/cart/add", methods=["POST"])
def cart_add():
    try:
        pid = int(request.form.get("product_id", 0))
        qty = max(1, min(20, int(request.form.get("quantity", 1))))
    except ValueError:
        flash("Invalid product or quantity.", "danger")
        return redirect(request.referrer or url_for("products"))

    product = query("SELECT id, name, stock FROM products WHERE id=%s", (pid,), one=True)
    if not product:
        flash("Product not found.", "danger")
        return redirect(url_for("products"))

    if session.get("user_id"):
        query("""INSERT INTO cart_items (user_id, product_id, quantity) VALUES (%s,%s,%s)
                 ON DUPLICATE KEY UPDATE quantity = LEAST(20, quantity + VALUES(quantity))""",
              (session["user_id"], pid, qty), commit=True)
    else:
        c = session.get("cart", {})
        c[str(pid)] = min(20, int(c.get(str(pid), 0)) + qty)
        session["cart"] = c

    if request.form.get("buy_now") == "1":
        return redirect(url_for("checkout"))

    flash(f"Added {product['name']} to your cart.", "success")
    return redirect(safe_next(request.form.get("next")) or request.referrer or url_for("cart"))


@app.route("/cart/update", methods=["POST"])
def cart_update():
    try:
        pid = int(request.form.get("product_id", 0))
        qty = int(request.form.get("quantity", 1))
    except ValueError:
        return redirect(url_for("cart"))

    if session.get("user_id"):
        if qty <= 0:
            query("DELETE FROM cart_items WHERE user_id=%s AND product_id=%s",
                  (session["user_id"], pid), commit=True)
        else:
            query("UPDATE cart_items SET quantity=%s WHERE user_id=%s AND product_id=%s",
                  (min(20, qty), session["user_id"], pid), commit=True)
    else:
        c = session.get("cart", {})
        if qty <= 0:
            c.pop(str(pid), None)
        else:
            c[str(pid)] = min(20, qty)
        session["cart"] = c
    flash("Cart updated.", "info")
    return redirect(url_for("cart"))


@app.route("/cart/remove/<int:pid>", methods=["POST"])
def cart_remove(pid):
    if session.get("user_id"):
        query("DELETE FROM cart_items WHERE user_id=%s AND product_id=%s",
              (session["user_id"], pid), commit=True)
    else:
        c = session.get("cart", {})
        c.pop(str(pid), None)
        session["cart"] = c
    flash("Item removed from cart.", "info")
    return redirect(url_for("cart"))


@app.route("/wishlist")
def wishlist():
    ids = list(get_wishlist_ids())
    items = get_products_by_ids(ids)
    return render_template("wishlist.html", items=items)


@app.route("/wishlist/toggle/<int:pid>", methods=["POST"])
def wishlist_toggle(pid):
    product = query("SELECT id, name FROM products WHERE id=%s", (pid,), one=True)
    if not product:
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": False}), 404
        flash("Product not found.", "danger")
        return redirect(url_for("products"))

    added = False
    if session.get("user_id"):
        exists = query("SELECT id FROM wishlist_items WHERE user_id=%s AND product_id=%s",
                       (session["user_id"], pid), one=True)
        if exists:
            query("DELETE FROM wishlist_items WHERE id=%s", (exists["id"],), commit=True)
        else:
            query("INSERT INTO wishlist_items (user_id, product_id) VALUES (%s,%s)",
                  (session["user_id"], pid), commit=True)
            added = True
    else:
        w = [int(x) for x in session.get("wishlist", []) if str(x).isdigit()]
        if pid in w:
            w.remove(pid)
        else:
            w.append(pid)
            added = True
        session["wishlist"] = w

    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"ok": True, "added": added, "count": len(get_wishlist_ids())})

    flash(
        f"{'Saved' if added else 'Removed'} {product['name']} {'to' if added else 'from'} your wishlist.",
        "success" if added else "info",
    )
    return redirect(safe_next(request.form.get("next")) or request.referrer or url_for("wishlist"))


# ------------------------------------------------------------------ checkout & orders
@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    cart_map = get_cart_map()
    if not cart_map:
        flash("Your cart is empty.", "warning")
        return redirect(url_for("products"))

    items = get_products_by_ids(list(cart_map.keys()))
    subtotal = sum(float(i["price"]) * cart_map[i["id"]] for i in items)
    shipping = 0.0 if subtotal >= 10000 else 199.0
    total = subtotal + shipping
    user = query("SELECT * FROM users WHERE id=%s", (session["user_id"],), one=True)

    if request.method == "POST":
        name = request.form.get("shipping_name", "").strip()
        phone = request.form.get("shipping_phone", "").strip()
        address = request.form.get("shipping_address", "").strip()
        pincode = request.form.get("shipping_pincode", "").strip()
        payment = request.form.get("payment_method", "Cash on Delivery").strip()

        if not name or not phone or not address or not (pincode.isdigit() and len(pincode) == 6):
            flash("Please provide full shipping details and a valid 6-digit PIN code.", "danger")
        else:
            order_no = f"IOE-{datetime.now().strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"
            oid = query(
                """INSERT INTO orders (user_id, order_number, total_amount, status,
                   shipping_name, shipping_phone, shipping_address, shipping_pincode, payment_method)
                   VALUES (%s,%s,%s,'Confirmed',%s,%s,%s,%s,%s)""",
                (session["user_id"], order_no, total, name, phone, address, pincode, payment),
                commit=True,
            )
            for it in items:
                qty = cart_map[it["id"]]
                query(
                    "INSERT INTO order_items (order_id, product_id, product_name, unit_price, quantity) VALUES (%s,%s,%s,%s,%s)",
                    (oid, it["id"], it["name"], it["price"], qty),
                    commit=True,
                )
                query("UPDATE products SET stock = GREATEST(0, stock - %s) WHERE id=%s",
                      (qty, it["id"]), commit=True)

            query("DELETE FROM cart_items WHERE user_id=%s", (session["user_id"],), commit=True)
            session["pincode"] = pincode
            flash(f"Order {order_no} confirmed!", "success")
            return redirect(url_for("order_detail", oid=oid))

    return render_template("checkout.html", items=items, cart_map=cart_map,
                           subtotal=subtotal, shipping=shipping, total=total, user=user)


@app.route("/orders")
@login_required
def orders():
    rows = query("SELECT * FROM orders WHERE user_id=%s ORDER BY id DESC", (session["user_id"],))
    return render_template("orders.html", orders=rows)


@app.route("/order/<int:oid>")
@login_required
def order_detail(oid):
    order = query("SELECT * FROM orders WHERE id=%s AND user_id=%s",
                  (oid, session["user_id"]), one=True)
    if not order:
        flash("Order not found.", "danger")
        return redirect(url_for("orders"))
    items = query("""SELECT oi.*, p.image, c.slug AS category_slug
                     FROM order_items oi
                     LEFT JOIN products p ON p.id=oi.product_id
                     LEFT JOIN categories c ON c.id=p.category_id
                     WHERE oi.order_id=%s""", (oid,))
    return render_template("order_detail.html", order=order, items=items)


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
            if user.get("pincode"):
                session["pincode"] = user["pincode"]
            merge_guest_state(user["id"])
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


@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    user = query("SELECT * FROM users WHERE id=%s", (session["user_id"],), one=True)
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        address = request.form.get("address", "").strip()
        pincode = request.form.get("pincode", "").strip()
        if not name:
            flash("Name cannot be empty.", "danger")
        else:
            query("UPDATE users SET name=%s, phone=%s, address=%s, pincode=%s WHERE id=%s",
                  (name, phone, address, pincode, session["user_id"]), commit=True)
            session["user_name"] = name
            if pincode.isdigit() and len(pincode) == 6:
                session["pincode"] = pincode
            flash("Profile updated.", "success")
            return redirect(url_for("profile"))
    return render_template("profile.html", user=user)


@app.route("/dashboard")
@login_required
def dashboard():
    uid = session["user_id"]
    reqs = query("""SELECT r.*, c.name AS category_name,
                    (SELECT COUNT(*) FROM recommendations rc WHERE rc.requirement_id=r.id) AS results
                    FROM requirements r JOIN categories c ON c.id=r.category_id
                    WHERE r.user_id=%s ORDER BY r.id DESC LIMIT 6""", (uid,))
    saved = query("""SELECT cm.*, a.name AS n1, b.name AS n2, d.name AS n3
                     FROM comparisons cm
                     JOIN products a ON a.id=cm.product1_id
                     JOIN products b ON b.id=cm.product2_id
                     LEFT JOIN products d ON d.id=cm.product3_id
                     WHERE cm.user_id=%s ORDER BY cm.id DESC LIMIT 6""", (uid,))
    recent_orders = query("SELECT * FROM orders WHERE user_id=%s ORDER BY id DESC LIMIT 5", (uid,))
    return render_template("dashboard.html", reqs=reqs, saved=saved, recent_orders=recent_orders)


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
            brands = [r["brand"] for r in query("SELECT DISTINCT brand FROM products ORDER BY brand")]
            return render_template("consult.html", categories=get_categories(), f=request.form,
                                   brands=brands, labels=rec.LABELS, cols=rec.COLUMNS)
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
    return render_template("results.html", req=req, recs=recs, weights=list(zip(rec.LABELS, weights)),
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

    # Best product per criterion for side-by-side highlight
    best_by = {
        "price": min(items, key=lambda p: float(p["price"]))["id"],
        "rating": max(items, key=lambda p: float(p["rating"]))["id"],
        "performance": max(items, key=lambda p: int(p["performance"]))["id"],
        "reliability": max(items, key=lambda p: int(p["reliability"]))["id"],
        "energy_efficiency": max(items, key=lambda p: int(p["energy_efficiency"]))["id"],
        "warranty_months": max(items, key=lambda p: int(p["warranty_months"]))["id"],
        "score": best["id"],
    }
    return render_template("compare.html", items=items, scores=scores, score_label=label,
                           best=best, best_by=best_by, req_id=req_id, ids=ids)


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
            ("Rating", lambda p: f"{p['rating']} / 5 ({p['review_count']} reviews)"),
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
    table = Table(data, colWidths=[120] + [(landscape(A4)[0] - 60 - 120) / len(items)] * len(items))
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F2942")),
        ("BACKGROUND", (0, 1), (0, -1), colors.HexColor("#EDF3FB")),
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
        admin = query("SELECT * FROM admins WHERE username=%s",
                      (request.form.get("username", "").strip(),), one=True)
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
              for t in ("users", "products", "categories", "orders", "requirements", "comparisons")}
    revenue = query("SELECT COALESCE(SUM(total_amount), 0) AS rev FROM orders", one=True)["rev"]
    per_cat = query("""SELECT c.name, COUNT(p.id) AS total FROM categories c
                       LEFT JOIN products p ON p.category_id=c.id GROUP BY c.id ORDER BY c.id""")
    recent_users = query("SELECT id, name, email, created_at FROM users ORDER BY id DESC LIMIT 5")
    recent_orders = query("SELECT * FROM orders ORDER BY id DESC LIMIT 5")
    return render_template("admin_dashboard.html", counts=counts, revenue=revenue,
                           per_cat=per_cat, recent_users=recent_users, recent_orders=recent_orders)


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
        mrp_raw = f.get("mrp", "").strip()
        mrp = float(mrp_raw) if mrp_raw else None
        data = {
            "category_id": int(f["category_id"]),
            "name": f["name"].strip(),
            "brand": f["brand"].strip(),
            "price": float(f["price"]),
            "mrp": mrp,
            "stock": max(0, int(f.get("stock", 15))),
            "specs": f["specs"].strip(),
            "description": f.get("description", "").strip(),
            "performance": int(f["performance"]),
            "reliability": int(f["reliability"]),
            "energy_efficiency": int(f["energy_efficiency"]),
            "warranty_months": int(f["warranty_months"]),
            "is_bestseller": 1 if f.get("is_bestseller") else 0,
            "is_trending": 1 if f.get("is_trending") else 0,
        }
    except (ValueError, KeyError):
        return None, "Please fill every field with valid values."
    if not data["name"] or not data["brand"] or not data["specs"]:
        return None, "Name, brand and specifications are required."
    if data["price"] <= 0 or data["warranty_months"] < 0:
        return None, "Price must be above 0 and warranty cannot be negative."
    if data["mrp"] is not None and data["mrp"] < data["price"]:
        return None, "MRP cannot be lower than selling price."
    if not all(1 <= data[k] <= 10 for k in ("performance", "reliability", "energy_efficiency")):
        return None, "Ratings must be between 1 and 10."

    upload = request.files.get("image")
    if upload and upload.filename:
        ext = upload.filename.rsplit(".", 1)[-1].lower() if "." in upload.filename else ""
        if ext not in ALLOWED_IMAGES or not valid_image_bytes(upload.stream, ext):
            return None, "Invalid image file. Upload a valid png, jpg, jpeg, svg or webp."
        filename = f"{secrets.token_hex(4)}_{secure_filename(upload.filename)}"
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


@app.route("/admin/categories", methods=["GET", "POST"])
@admin_required
def admin_categories():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        slug = request.form.get("slug", "").strip().lower().replace(" ", "-")
        icon = request.form.get("icon", "📦").strip() or "📦"
        desc = request.form.get("description", "").strip()
        if not name or not slug:
            flash("Category name and slug are required.", "danger")
        elif query("SELECT id FROM categories WHERE name=%s", (name,), one=True):
            flash("Category already exists.", "warning")
        else:
            query("INSERT INTO categories (name, slug, icon, description) VALUES (%s,%s,%s,%s)",
                  (name, slug, icon, desc), commit=True)
            flash("Category added.", "success")
            return redirect(url_for("admin_categories"))
    return render_template("admin_categories.html", categories=get_categories())


@app.route("/admin/categories/<int:cid>/delete", methods=["POST"])
@admin_required
def admin_delete_category(cid):
    count = query("SELECT COUNT(*) AS n FROM products WHERE category_id=%s", (cid,), one=True)["n"]
    if count > 0:
        flash(f"Cannot delete category with {count} assigned product(s).", "warning")
    else:
        query("DELETE FROM categories WHERE id=%s", (cid,), commit=True)
        flash("Category deleted.", "info")
    return redirect(url_for("admin_categories"))


@app.route("/admin/users")
@admin_required
def admin_users():
    users = query("""SELECT u.*,
                     (SELECT COUNT(*) FROM orders o WHERE o.user_id=u.id) AS order_count,
                     (SELECT COUNT(*) FROM requirements r WHERE r.user_id=u.id) AS consult_count
                     FROM users u ORDER BY u.id DESC""")
    return render_template("admin_users.html", users=users)


@app.route("/admin/orders", methods=["GET", "POST"])
@admin_required
def admin_orders():
    if request.method == "POST":
        oid = request.form.get("order_id", type=int)
        status = request.form.get("status", "Confirmed")
        if oid and status in ("Confirmed", "Processing", "Shipped", "Delivered", "Cancelled"):
            query("UPDATE orders SET status=%s WHERE id=%s", (status, oid), commit=True)
            flash("Order status updated.", "success")
        return redirect(url_for("admin_orders"))
    orders_list = query("""SELECT o.*, u.name AS user_name, u.email AS user_email
                           FROM orders o JOIN users u ON u.id=o.user_id
                           ORDER BY o.id DESC""")
    return render_template("admin_orders.html", orders=orders_list)


@app.route("/admin/recommendations")
@admin_required
def admin_recommendations():
    logs = query("""SELECT r.*, u.name AS user_name, c.name AS category_name,
                    (SELECT p.name FROM recommendations rc JOIN products p ON p.id=rc.product_id
                     WHERE rc.requirement_id=r.id ORDER BY rc.rank_position LIMIT 1) AS top_product,
                    (SELECT rc.hybrid_score FROM recommendations rc
                     WHERE rc.requirement_id=r.id ORDER BY rc.rank_position LIMIT 1) AS top_score
                    FROM requirements r
                    JOIN users u ON u.id=r.user_id
                    JOIN categories c ON c.id=r.category_id
                    ORDER BY r.id DESC LIMIT 30""")
    return render_template("admin_recommendations.html", logs=logs)


if __name__ == "__main__":
    init_db()
    debug_mode = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    app.run(host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "5000")), debug=debug_mode)

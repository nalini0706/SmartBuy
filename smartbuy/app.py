"""
SmartBuy — AI-Based Product Price Comparison & Deal Recommendation System
Flow: User -> Search Product -> Collect Prices -> Compare -> Analyze Deals -> Recommend Best Option
"""
from functools import wraps
import json
import math
import os
import secrets
import time
from urllib.parse import urlsplit

from flask import Flask, render_template, request, jsonify, redirect, url_for, session, flash
from database import get_connection
from recommend import score_offers
from werkzeug.security import check_password_hash, generate_password_hash
import datetime

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)


SECURITY_QUESTIONS = [
    "What was the name of your first school?",
    "What was the name of your childhood best friend?",
    "What was the name of your first pet?",
    "Which teacher do you remember most?",
]
MAX_RESET_ATTEMPTS = 5
LOCK_SECONDS = 15 * 60


def normalize_answer(answer):
    """Ignore capital letters and extra spaces in security answers."""
    return " ".join(answer.lower().split())


# ---------- Form security (CSRF protection) ----------

def csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return session["csrf_token"]


app.jinja_env.globals["csrf_token"] = csrf_token
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


@app.before_request
def check_csrf():
    if request.method != "POST":
        return None
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")
    if expected and secrets.compare_digest(sent.encode(), expected.encode()):
        return None
    if request.path.startswith("/api/"):
        return jsonify({"error": "Your page expired. Refresh and try again."}), 400
    flash("Your page expired. Please try again.", "error")
    return redirect(request.full_path)


def login_required(view):
    @wraps(view)
    def wrapped_view(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)

    return wrapped_view


def is_safe_next(target):
    """Allow only paths on this site, e.g. /product/3."""
    if not target or not target.startswith("/") or "\\" in target or not target.isprintable():
        return False
    parts = urlsplit(target)
    return not parts.scheme and not parts.netloc and not target.startswith("//")


def mark_triggered_alerts(conn, user_id):
    """Flag alerts whose target price is met by an in-stock offer."""
    conn.execute(
        """UPDATE price_alerts SET triggered = 1
           WHERE user_id = ? AND triggered = 0
             AND typeof(target_price) IN ('integer', 'real')
             AND EXISTS (SELECT 1 FROM prices pr
                         WHERE pr.product_id = price_alerts.product_id
                           AND pr.in_stock = 1
                           AND pr.current_price <= price_alerts.target_price)""",
        (user_id,),
    )
    conn.commit()


# ---------- Data access helpers ----------

def search_products(query, category=""):
    conn = get_connection()
    rows = conn.execute(
        """SELECT p.product_id, p.name, p.category, p.image_emoji, p.description,
                  MIN(pr.current_price) AS best_price,
                  MAX(pr.rating) AS rating,
                  MAX(CASE WHEN pr.original_price > 0
                      THEN ROUND((pr.original_price - pr.current_price) * 100.0 / pr.original_price, 0)
                      ELSE 0 END) AS discount_pct
           FROM products p LEFT JOIN prices pr ON pr.product_id = p.product_id
           WHERE p.name LIKE ? AND (? = '' OR p.category = ?)
           GROUP BY p.product_id ORDER BY p.name""",
        (f"%{query}%", category, category),
    ).fetchall()
    conn.close()
    return decorate_products(rows)


def get_all_products():
    conn = get_connection()
    rows = conn.execute(
        """SELECT p.product_id, p.name, p.category, p.image_emoji, p.description,
                  MIN(pr.current_price) AS best_price,
                  MAX(pr.rating) AS rating,
                  MAX(CASE WHEN pr.original_price > 0
                      THEN ROUND((pr.original_price - pr.current_price) * 100.0 / pr.original_price, 0)
                      ELSE 0 END) AS discount_pct
           FROM products p LEFT JOIN prices pr ON pr.product_id = p.product_id
           GROUP BY p.product_id ORDER BY p.name"""
    ).fetchall()
    conn.close()
    return decorate_products(rows)


def decorate_products(rows):
    """Add stable visual assets while keeping product data in SQLite."""
    products = []
    for row in rows:
        product = dict(row)
        product["image_url"] = product_image_url(product["category"], product["name"])
        product["image_fallback"] = f"{category_image_url(product['category'])}&v=6"
        product["best_price"] = product["best_price"] or 0
        product["rating"] = round(product["rating"] or 0, 1)
        product["discount_pct"] = int(product["discount_pct"] or 0)
        products.append(product)
    return products


def product_image_url(category, product_name=None):
    product_images = {
        "iPhone 16": "https://images.unsplash.com/photo-1511707171634-5f897ff02aa9",
        "iPhone 16 Pro": "https://images.unsplash.com/photo-1592286927505-2fd9f07f7b5b",
        "Samsung Galaxy S24": "https://images.unsplash.com/photo-1610945265064-0e34e5519bbf",
        "Redmi Note 14": "https://images.unsplash.com/photo-1598327105666-5b89351aff97",
        "OnePlus 13": "https://images.unsplash.com/photo-1603899122634-f086ca5f5ddd",
        "Samsung Galaxy Z Flip 6": "https://images.unsplash.com/photo-1616348436168-de43ad0db179",
        "Nothing Phone 3": "https://images.unsplash.com/photo-1556656793-08538906a9f8",
        "Google Pixel 9": "https://images.unsplash.com/photo-1510557880182-3d4d3cba35a5",
        "MacBook Air M3": "https://images.unsplash.com/photo-1496181133206-80ce9b88a853",
        "Dell XPS 13": "https://images.unsplash.com/photo-1517336714739-489689fd1ca8",
        "HP Spectre x360": "https://images.unsplash.com/photo-1541807084-5c52b6b3adef",
        "Lenovo Yoga Slim 7": "https://images.unsplash.com/photo-1525547719571-a2d4ac8945e2",
        "ASUS ROG Gaming Laptop": "https://images.unsplash.com/photo-1593642702821-c8da6771f0c6",
        "boAt Airdopes 141": "https://images.unsplash.com/photo-1606220945770-b5b6c2c55bf1",
        "Sony WH-1000XM5": "https://images.unsplash.com/photo-1505740420928-5e560c06d30e",
        "Apple AirPods Pro 2": "https://images.unsplash.com/photo-1600294037681-c80b4cb5b434",
        "Bose QuietComfort Ultra": "https://images.unsplash.com/photo-1546435770-a3e426bf472b",
        "Sennheiser Momentum 4": "https://images.unsplash.com/photo-1487215078519-e21cc028cb29",
        "JBL Live Beam 3": "https://images.unsplash.com/photo-1583394838336-acd977736f90",
        "Samsung 55-inch QLED TV": "https://images.unsplash.com/photo-1593784991095-a205069470b6",
        "Sony Bravia 55-inch OLED TV": "https://images.unsplash.com/photo-1461151304267-38535e780c79",
        "LG 65-inch NanoCell TV": "https://images.unsplash.com/photo-1593359677879-a4bb92f829d1",
        "TCL 55-inch 4K Google TV": "https://images.unsplash.com/photo-1601944177325-f8867652837f",
        "Canon EOS R50": "https://images.unsplash.com/photo-1516035069371-29a1b244cc32",
        "GoPro HERO12 Black": "https://images.unsplash.com/photo-1526170375885-4d8ecf77b99f",
        "Sony Alpha A6400": "https://images.unsplash.com/photo-1502920917128-1aa500764cbd",
        "DJI Osmo Pocket 3": "https://images.unsplash.com/photo-1516035069371-29a1b244cc32",
        "PlayStation 5 Slim": "https://images.unsplash.com/photo-1606813907291-d86efa9b94db",
        "ASUS ROG Gaming Laptop": "https://images.unsplash.com/photo-1496181133206-80ce9b88a853",
        "Xbox Series X": "https://images.unsplash.com/photo-1621259182978-fbf93132d53d",
        "Nintendo Switch OLED": "https://images.unsplash.com/photo-1578303512597-81e6cc155b3e",
        "Kindle Paperwhite": "https://images.unsplash.com/photo-1544947950-fa07a98d237f",
        "Xiaomi Pad 7": "https://images.unsplash.com/photo-1544244015-0df4b3ffc6b0",
        "Samsung Galaxy Tab S10": "https://images.unsplash.com/photo-1561154464-82e9adf32764",
        "OnePlus Pad 2": "https://images.unsplash.com/photo-1585790050230-5dd28404ccb9",
        "Apple Watch Series 10": "https://images.unsplash.com/photo-1523275335684-37898b6baf30",
        "Samsung Galaxy Watch 7": "https://images.unsplash.com/photo-1508685096489-7aacd43bd3b1",
        "Fitbit Charge 6": "https://images.unsplash.com/photo-1576243345690-4e4b79b63288",
        "Dyson V12 Detect Slim": "https://images.unsplash.com/photo-1558317374-067fb5f30001",
        "Philips Air Fryer XL": "https://images.unsplash.com/photo-1585325701956-60dd9c8553bc",
        "iRobot Roomba i5": "https://images.unsplash.com/photo-1581578731548-c64695cc6952",
    }
    category_images = {
        "Smartphones": "https://images.unsplash.com/photo-1511707171634-5f897ff02aa9?auto=format&fit=crop&w=900&q=90",
        "Laptops": "https://images.unsplash.com/photo-1496181133206-80ce9b88a853?auto=format&fit=crop&w=900&q=90",
        "Audio": "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?auto=format&fit=crop&w=900&q=90",
        "TVs": "https://images.unsplash.com/photo-1593784991095-a205069470b6?auto=format&fit=crop&w=900&q=90",
        "Cameras": "https://images.unsplash.com/photo-1516035069371-29a1b244cc32?auto=format&fit=crop&w=900&q=90",
        "Gaming": "https://images.unsplash.com/photo-1605901309584-818e25960a8f?auto=format&fit=crop&w=900&q=90",
        "Home": "https://images.unsplash.com/photo-1555041469-a586c61ea9bc?auto=format&fit=crop&w=900&q=90",
        "Tablets & E-readers": "https://images.unsplash.com/photo-1544244015-0df4b3ffc6b0?auto=format&fit=crop&w=900&q=90",
        "Wearables": "https://images.unsplash.com/photo-1523275335684-37898b6baf30?auto=format&fit=crop&w=900&q=90",
    }
    category_text = (category or "").strip().lower()
    image_url = category_image_url(category)
    for mapped_name, candidate_url in product_images.items():
        if mapped_name == product_name:
            return f"{candidate_url}?auto=format&fit=crop&w=900&q=90&v=5"
    for category_name, candidate_url in category_images.items():
        if category_text == category_name.lower() or category_name.lower() in category_text:
            image_url = candidate_url
            break
    return f"{image_url}&v=5"


def category_image_url(category):
    category_images = {
        "Smartphones": "https://images.unsplash.com/photo-1511707171634-5f897ff02aa9?auto=format&fit=crop&w=900&q=90",
        "Laptops": "https://images.unsplash.com/photo-1496181133206-80ce9b88a853?auto=format&fit=crop&w=900&q=90",
        "Audio": "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?auto=format&fit=crop&w=900&q=90",
        "TVs": "https://images.unsplash.com/photo-1593784991095-a205069470b6?auto=format&fit=crop&w=900&q=90",
        "Cameras": "https://images.unsplash.com/photo-1516035069371-29a1b244cc32?auto=format&fit=crop&w=900&q=90",
        "Gaming": "https://images.unsplash.com/photo-1605901309584-818e25960a8f?auto=format&fit=crop&w=900&q=90",
        "Home": "https://images.unsplash.com/photo-1581571937662-811f2e7e7e5f?auto=format&fit=crop&w=900&q=90",
        "Tablets & E-readers": "https://images.unsplash.com/photo-1544244015-0df4b3ffc6b0?auto=format&fit=crop&w=900&q=90",
        "Wearables": "https://images.unsplash.com/photo-1523275335684-37898b6baf30?auto=format&fit=crop&w=900&q=90",
    }
    category_text = (category or "").strip().lower()
    for category_name, candidate_url in category_images.items():
        if category_text == category_name.lower() or category_name.lower() in category_text:
            return candidate_url
    return category_images["Audio"]


def product_highlights(name, category, specs):
    highlights = {
        "Smartphones": ["Bright everyday display", "Reliable all-day battery", "Fast performance for apps and photos"],
        "Laptops": ["Comfortable productivity setup", "Fast solid-state storage", "Built for work and multitasking"],
        "Audio": ["Clear, detailed sound", "Comfortable for longer listening", "Wireless convenience"],
        "TVs": ["Sharp 4K entertainment", "Smart streaming platform", "Vivid color and contrast"],
        "Cameras": ["Detailed photo capture", "Steady high-quality video", "Easy sharing and connectivity"],
        "Gaming": ["Responsive performance", "Immersive entertainment", "Designed for longer sessions"],
        "Tablets & E-readers": ["Lightweight everyday design", "Comfortable reading and viewing", "Portable battery-friendly use"],
        "Wearables": ["Useful activity tracking", "Quick glance notifications", "Comfortable daily wear"],
        "Home": ["Practical everyday automation", "Simple controls", "Designed for convenient routines"],
    }
    return highlights.get(category, ["Carefully selected product", "Useful everyday features", "Strong value across stores"])


def get_offers_for_product(product_id):
    conn = get_connection()
    rows = conn.execute(
        """SELECT p.current_price, p.original_price, p.rating, p.review_count,
                  p.in_stock, s.name AS store_name, s.delivery_days, s.trust_score
              , p.store_url
           FROM prices p JOIN stores s ON p.store_id = s.store_id
           WHERE p.product_id = ?""",
        (product_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_price_history(product_id):
    conn = get_connection()
    rows = conn.execute(
        """SELECT ph.recorded_on, ph.price, s.name AS store_name
           FROM price_history ph JOIN stores s ON ph.store_id = s.store_id
           WHERE ph.product_id = ? ORDER BY ph.recorded_on""",
        (product_id,),
    ).fetchall()
    conn.close()

    history = {}
    for r in rows:
        history.setdefault(r["store_name"], []).append(
            {"date": r["recorded_on"], "price": r["price"]}
        )
    return history


def get_product(product_id):
    conn = get_connection()
    row = conn.execute(
        "SELECT product_id, name, category, image_emoji, description, specs FROM products WHERE product_id = ?",
        (product_id,),
    ).fetchone()
    conn.close()
    if not row:
        return None
    product = dict(row)
    product["image_url"] = product_image_url(product["category"], product["name"])
    product["image_fallback"] = category_image_url(product["category"])
    product["description"] = product["description"] or f"A thoughtfully selected {product['category'].lower()} product for everyday use, with strong value across trusted stores."
    try:
        product["specs"] = json.loads(product["specs"] or "{}")
    except (TypeError, ValueError):
        product["specs"] = {}
    product["highlights"] = product_highlights(product["name"], product["category"], product["specs"])
    return product


def get_wishlist_ids(user_id):
    conn = get_connection()
    rows = conn.execute("SELECT product_id FROM wishlist WHERE user_id = ?", (user_id,)).fetchall()
    conn.close()
    return {row["product_id"] for row in rows}


def get_products_by_ids(product_ids):
    if not product_ids:
        return []
    placeholders = ",".join("?" for _ in product_ids)
    conn = get_connection()
    rows = conn.execute(
        f"""SELECT p.product_id, p.name, p.category, p.image_emoji, p.description,
                   MIN(pr.current_price) AS best_price,
                   MAX(pr.rating) AS rating,
                   MAX(CASE WHEN pr.original_price > 0
                       THEN ROUND((pr.original_price - pr.current_price) * 100.0 / pr.original_price, 0)
                       ELSE 0 END) AS discount_pct
            FROM products p LEFT JOIN prices pr ON pr.product_id = p.product_id
            WHERE p.product_id IN ({placeholders})
            GROUP BY p.product_id""",
        product_ids,
    ).fetchall()
    conn.close()
    products = decorate_products(rows)
    order = {product_id: index for index, product_id in enumerate(product_ids)}
    return sorted(products, key=lambda product: order[product["product_id"]])


def price_trend(history):
    """Overall trend across stores: compare avg of last 7 days vs prior 7 days."""
    all_points = [p for series in history.values() for p in series]
    if len(all_points) < 2:
        return {"direction": "flat", "change_pct": 0.0}

    by_date = {}
    for p in all_points:
        by_date.setdefault(p["date"], []).append(p["price"])
    dates = sorted(by_date.keys())
    daily_avg = [sum(by_date[d]) / len(by_date[d]) for d in dates]

    recent = daily_avg[-7:]
    prior = daily_avg[-14:-7] if len(daily_avg) >= 14 else daily_avg[:-7]
    if not prior:
        prior = [daily_avg[0]]

    recent_avg = sum(recent) / len(recent)
    prior_avg = sum(prior) / len(prior)
    change_pct = round(((recent_avg - prior_avg) / prior_avg) * 100, 1) if prior_avg else 0.0

    direction = "flat"
    if change_pct > 1:
        direction = "up"
    elif change_pct < -1:
        direction = "down"
    return {"direction": direction, "change_pct": change_pct}


# ---------- Routes ----------

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")

        conn = get_connection()
        user = conn.execute(
            "SELECT user_id, name, email, password_hash FROM users WHERE email = ?",
            (email,),
        ).fetchone()
        conn.close()

        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["user_id"]
            session["user_name"] = user["name"]
            next_page = request.args.get("next")
            return redirect(next_page if is_safe_next(next_page) else url_for("index"))

        flash("That email or password is incorrect.", "error")

    return render_template("login.html")


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        question = request.form.get("security_question", "")
        answer = normalize_answer(request.form.get("security_answer", ""))

        if not name or not email or len(password) < 6:
            flash("Enter your name and email, and use a password with at least 6 characters.", "error")
            return render_template("signup.html", questions=SECURITY_QUESTIONS)

        if question not in SECURITY_QUESTIONS or len(answer) < 2:
            flash("Choose a security question and enter an answer.", "error")
            return render_template("signup.html", questions=SECURITY_QUESTIONS)

        conn = get_connection()
        try:
            cursor = conn.execute(
                """INSERT INTO users (name, email, password_hash, security_question, security_answer_hash)
                   VALUES (?, ?, ?, ?, ?)""",
                (name, email, generate_password_hash(password), question, generate_password_hash(answer)),
            )
            conn.commit()
        except Exception:
            conn.close()
            flash("An account with that email already exists.", "error")
            return render_template("signup.html", questions=SECURITY_QUESTIONS)
        conn.close()

        session.clear()
        session["user_id"] = cursor.lastrowid
        session["user_name"] = name
        return redirect(url_for("index"))

    return render_template("signup.html", questions=SECURITY_QUESTIONS)


@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        question = request.form.get("security_question", "")
        answer = normalize_answer(request.form.get("security_answer", ""))
        password = request.form.get("password", "")

        if len(password) < 6:
            flash("Use a new password with at least 6 characters.", "error")
        elif password != request.form.get("confirm_password", ""):
            flash("The two passwords do not match.", "error")
        elif reset_password(email, question, answer, password):
            session.clear()
            flash("Password changed. Sign in with your new password.", "success")
            return redirect(url_for("login"))
        else:
            # Same message for every failure, so nobody can find out which emails are registered.
            flash("Those details don't match, or there were too many attempts. Try again later.", "error")

    return render_template("forgot_password.html", questions=SECURITY_QUESTIONS)


def reset_password(email, question, answer, new_password):
    conn = get_connection()
    user = conn.execute(
        """SELECT user_id, security_question, security_answer_hash, reset_failures, reset_locked_until
           FROM users WHERE email = ?""",
        (email,),
    ).fetchone()
    success = False
    if user and user["security_answer_hash"] and time.time() >= user["reset_locked_until"]:
        if question == user["security_question"] and check_password_hash(user["security_answer_hash"], answer):
            conn.execute(
                "UPDATE users SET password_hash = ?, reset_failures = 0, reset_locked_until = 0 WHERE user_id = ?",
                (generate_password_hash(new_password), user["user_id"]),
            )
            success = True
        else:
            failures = user["reset_failures"] + 1
            locked_until = 0
            if failures >= MAX_RESET_ATTEMPTS:
                failures, locked_until = 0, time.time() + LOCK_SECONDS
            conn.execute(
                "UPDATE users SET reset_failures = ?, reset_locked_until = ? WHERE user_id = ?",
                (failures, locked_until, user["user_id"]),
            )
        conn.commit()
    conn.close()
    return success


@app.route("/security-question", methods=["POST"])
@login_required
def set_security_question():
    """Lets accounts created earlier add a security question."""
    question = request.form.get("security_question", "")
    answer = normalize_answer(request.form.get("security_answer", ""))
    conn = get_connection()
    user = conn.execute("SELECT password_hash FROM users WHERE user_id = ?", (session["user_id"],)).fetchone()
    if not user or not check_password_hash(user["password_hash"], request.form.get("password", "")):
        flash("Your current password is incorrect.", "error")
    elif question not in SECURITY_QUESTIONS or len(answer) < 2:
        flash("Choose a security question and enter an answer.", "error")
    else:
        conn.execute(
            "UPDATE users SET security_question = ?, security_answer_hash = ? WHERE user_id = ?",
            (question, generate_password_hash(answer), session["user_id"]),
        )
        conn.commit()
        flash("Security question saved.", "success")
    conn.close()
    return redirect(url_for("dashboard"))


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def index():
    products = get_all_products()
    categories = sorted({product["category"] for product in products})
    wishlist_ids = get_wishlist_ids(session["user_id"])
    return render_template("index.html", products=products, categories=categories, wishlist_ids=wishlist_ids)


@app.route("/api/search")
@login_required
def api_search():
    query = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    results = search_products(query, category) if query or category else get_all_products()
    wishlist_ids = get_wishlist_ids(session["user_id"])
    for product in results:
        product["is_wishlisted"] = product["product_id"] in wishlist_ids
    return jsonify(results)


@app.route("/product/<int:product_id>")
@login_required
def product_detail(product_id):
    product = get_product(product_id)
    if not product:
        return "Product not found", 404

    offers = get_offers_for_product(product_id)
    offers = score_offers(offers)
    history = get_price_history(product_id)
    trend = price_trend(history)
    product["is_wishlisted"] = product_id in get_wishlist_ids(session["user_id"])

    return render_template(
        "results.html",
        product=product,
        offers=offers,
        history=history,
        trend=trend,
    )


@app.route("/api/wishlist", methods=["POST"])
@login_required
def toggle_wishlist():
    data = request.get_json(force=True)
    try:
        product_id = int(data.get("product_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "A valid product_id is required"}), 400

    action = data.get("action", "add")
    conn = get_connection()
    product = conn.execute("SELECT product_id FROM products WHERE product_id = ?", (product_id,)).fetchone()
    if not product:
        conn.close()
        return jsonify({"error": "Product not found"}), 404
    if action == "remove":
        conn.execute("DELETE FROM wishlist WHERE user_id = ? AND product_id = ?", (session["user_id"], product_id))
        saved = False
    else:
        conn.execute("INSERT OR IGNORE INTO wishlist (user_id, product_id) VALUES (?, ?)", (session["user_id"], product_id))
        saved = True
    conn.commit()
    conn.close()
    return jsonify({"saved": saved})


@app.route("/dashboard")
@login_required
def dashboard():
    wishlist = get_products_by_ids(list(get_wishlist_ids(session["user_id"])))
    conn = get_connection()
    mark_triggered_alerts(conn, session["user_id"])
    alerts = conn.execute(
        """SELECT a.alert_id, a.target_price, a.email, a.created_on, a.triggered,
                  p.name, p.product_id
           FROM price_alerts a JOIN products p ON p.product_id = a.product_id
           WHERE a.user_id = ? AND typeof(a.target_price) IN ('integer', 'real')
           ORDER BY a.created_on DESC""",
        (session["user_id"],),
    ).fetchall()
    conn.close()
    return render_template("dashboard.html", wishlist=wishlist, alerts=[dict(alert) for alert in alerts], questions=SECURITY_QUESTIONS)


@app.route("/wishlist/<int:product_id>/remove", methods=["POST"])
@login_required
def remove_wishlist_item(product_id):
    conn = get_connection()
    conn.execute("DELETE FROM wishlist WHERE user_id = ? AND product_id = ?", (session["user_id"], product_id))
    conn.commit()
    conn.close()
    return redirect(url_for("dashboard"))


@app.route("/alerts/<int:alert_id>/delete", methods=["POST"])
@login_required
def delete_alert(alert_id):
    conn = get_connection()
    # user_id is checked so that nobody can delete another person's alert
    conn.execute("DELETE FROM price_alerts WHERE alert_id = ? AND user_id = ?", (alert_id, session["user_id"]))
    conn.commit()
    conn.close()
    return redirect(url_for("dashboard"))


@app.route("/compare")
@login_required
def compare():
    raw_ids = request.args.get("ids", "")
    product_ids = []
    for value in raw_ids.split(","):
        try:
            product_id = int(value)
        except ValueError:
            continue
        if product_id not in product_ids:
            product_ids.append(product_id)
    product_ids = product_ids[:3]
    products = get_products_by_ids(product_ids)
    comparisons = []
    for product in products:
        offers = score_offers(get_offers_for_product(product["product_id"]))
        best = min(offers, key=lambda offer: offer["current_price"]) if offers else None
        comparisons.append({"product": product, "best": best, "offers": offers})
    return render_template("compare.html", comparisons=comparisons)


@app.route("/api/alert", methods=["POST"])
@login_required
def create_alert():
    data = request.get_json(force=True, silent=True)
    try:
        product_id = int(data.get("product_id"))
        target_price = float(data.get("target_price"))
    except (AttributeError, TypeError, ValueError, OverflowError):
        return jsonify({"error": "Enter a valid target price"}), 400
    if not math.isfinite(target_price) or target_price <= 0:
        return jsonify({"error": "Target price must be more than 0"}), 400
    email = str(data.get("email") or "").strip()

    if not get_product(product_id):
        return jsonify({"error": "Product not found"}), 404

    conn = get_connection()
    conn.execute(
        "INSERT INTO price_alerts (user_id, product_id, target_price, email) VALUES (?, ?, ?, ?)",
        (session["user_id"], product_id, target_price, email),
    )
    conn.commit()
    mark_triggered_alerts(conn, session["user_id"])
    conn.close()

    # Check immediately whether any current offer already qualifies
    in_stock_prices = [o["current_price"] for o in get_offers_for_product(product_id) if o["in_stock"]]
    best_price = min(in_stock_prices, default=None)
    already_triggered = best_price is not None and best_price <= target_price

    return jsonify({
        "status": "created",
        "already_triggered": already_triggered,
        "best_current_price": best_price,
    })


@app.route("/api/discount-calc")
@login_required
def discount_calc():
    """?original=1000&final=850  ->  discount amount + percent"""
    try:
        original = float(request.args.get("original"))
        final = float(request.args.get("final"))
    except (TypeError, ValueError):
        return jsonify({"error": "original and final must be numbers"}), 400

    if original <= 0:
        return jsonify({"error": "original must be > 0"}), 400

    discount_amount = round(original - final, 2)
    discount_pct = round((discount_amount / original) * 100, 2)
    return jsonify({
        "original_price": original,
        "final_price": final,
        "discount_amount": discount_amount,
        "discount_percent": discount_pct,
    })


if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", host="127.0.0.1", port=5000)
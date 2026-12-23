
import os
import io
import hmac
import hashlib
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, send_file, jsonify
)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import (
    LoginManager, UserMixin, login_user,
    login_required, logout_user, current_user
)
from dotenv import load_dotenv
import razorpay
from openpyxl import Workbook

load_dotenv()

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ["SECRET_KEY"]
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///shop.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"

# Payment gateway configuration
razorpay_client = razorpay.Client(
    auth=(
        os.environ.get("RAZORPAY_KEY_ID", ""),
        os.environ.get("RAZORPAY_KEY_SECRET", "")
    )
)

# Database model
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)


class Order(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    amount = db.Column(db.Integer, nullable=False)
    payment_id = db.Column(db.String(100))
    status = db.Column(db.String(30), default="pending")


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# Sample products
products = [
    {"id": 1, "name": "Smart Watch", "price": 1999},
    {"id": 2, "name": "Headphones", "price": 1499},
    {"id": 3, "name": "Running Shoes", "price": 2499},
    {"id": 4, "name": "Backpack", "price": 999},
    {"id": 5, "name": "Smart Phone", "price": 14999},
    {"id": 6, "name": "Bluetooth Speaker", "price": 1999}
]

@app.route("/")
def home():
    return render_template("index.html", products=products)


# Registration
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form["name"].strip()
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        if not name or not email or len(password) < 8:
            flash("Enter valid details and a password of at least 8 characters.")
            return redirect(url_for("register"))

        if User.query.filter_by(email=email).first():
            flash("Email already registered.")
            return redirect(url_for("register"))

        user = User(
            name=name,
            email=email,
            password=generate_password_hash(password)
        )
        db.session.add(user)
        db.session.commit()

        login_user(user)
        return redirect(url_for("home"))

    return render_template("register.html")


# Login
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        user = User.query.filter_by(email=email).first()

        if user and check_password_hash(user.password, password):
            login_user(user)
            return redirect(url_for("home"))

        flash("Invalid email or password.")

    return render_template("login.html")


@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("home"))


# Shopping cart
@app.route("/add/<int:product_id>")
def add_to_cart(product_id):
    if not any(p["id"] == product_id for p in products):
        return "Product not found", 404

    cart = session.get("cart", {})
    key = str(product_id)
    cart[key] = cart.get(key, 0) + 1
    session["cart"] = cart

    return redirect(url_for("home"))


@app.route("/cart")
def cart():
    cart_items = []
    total = 0

    for product_id, quantity in session.get("cart", {}).items():
        product = next(
            (p for p in products if p["id"] == int(product_id)), None
        )
        if product:
            item = {**product, "quantity": quantity}
            cart_items.append(item)
            total += product["price"] * quantity

    return render_template(
        "cart.html", cart_items=cart_items, total=total
    )


# Create payment order
@app.route("/create-payment", methods=["POST"])
@login_required
def create_payment():
    cart_data = session.get("cart", {})
    total = sum(
        p["price"] * cart_data.get(str(p["id"]), 0)
        for p in products
    )

    if total <= 0:
        return jsonify({"error": "Cart is empty"}), 400

    if not os.environ.get("RAZORPAY_KEY_ID") or not os.environ.get("RAZORPAY_KEY_SECRET"):
        return jsonify({"error": "Payment gateway is not configured"}), 503

    order_data = {
        "amount": total * 100,
        "currency": "INR",
        "receipt": f"user_{current_user.id}"
    }

    payment_order = razorpay_client.order.create(
        data=order_data
    )

    order = Order(
        user_id=current_user.id,
        amount=total,
        status="pending"
    )
    db.session.add(order)
    db.session.commit()

    return jsonify({
        "order_id": payment_order["id"],
        "amount": total * 100,
        "key": os.environ["RAZORPAY_KEY_ID"],
        "local_order_id": order.id
    })


# Verify payment
@app.route("/verify-payment", methods=["POST"])
@login_required
def verify_payment():
    data = request.get_json()
    payment_id = data.get("razorpay_payment_id", "")
    order_id = data.get("razorpay_order_id", "")
    signature = data.get("razorpay_signature", "")
    local_order_id = data.get("local_order_id")

    secret = os.environ.get("RAZORPAY_KEY_SECRET", "")

    if not all([payment_id, order_id, signature, secret]):
        return jsonify({"error": "Missing payment details"}), 400

    message = f"{order_id}|{payment_id}".encode()
    expected = hmac.new(
        secret.encode(), message, hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(expected, signature):
        return jsonify({"error": "Invalid payment signature"}), 400

    order = db.session.get(Order, local_order_id)

    if not order or order.user_id != current_user.id:
        return jsonify({"error": "Invalid order"}), 404

    if order.status == "paid":
        return jsonify({"status": "success"})

    order.payment_id = payment_id
    order.status = "paid"
    db.session.commit()

    session["cart"] = {}
    return jsonify({"status": "success"})


# Export customer records to Excel
@app.route("/export-excel")
@login_required
def export_excel():
    # Restrict this endpoint to an authorized admin in production.
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Customer Records"

    sheet.append(["Customer ID", "Name", "Email"])

    for user in User.query.order_by(User.id).all():
        sheet.append([user.id, user.name, user.email])

    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)

    return send_file(
        output,
        as_attachment=True,
        download_name="customer_records.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )


with app.app_context():
    db.create_all()


if __name__ == "__main__":
    app.run(debug=True)

from flask import Flask, render_template, request, redirect, session
import mysql.connector
import random
import os
from werkzeug.utils import secure_filename

from recipes import get_lazy_recipe
# ML imports
from MachineLearning.recommend import get_recommendations
from MachineLearning.recommender import train_model, recommend as ml_recommend

app = Flask(__name__)
app.secret_key = "secret123"

# ================= DB CONNECTION =================
db = mysql.connector.connect(
    host="localhost",
    user="root",
    password="",
    database="Mealzo"
)

cursor = db.cursor(buffered=True)

# ================= HOME + SEARCH =================

@app.route('/', methods=['GET', 'POST'])
def home():
    query = ""
    results = []

    cursor = db.cursor(dictionary=True)

    # 🔍 SEARCH
    if request.method == 'POST':
        query = request.form.get('search')

        if query:
            search_cursor = db.cursor(dictionary=True)

            search_term = "%" + query + "%"

            search_cursor.execute("""
                SELECT 
                    r.name AS restaurant_name,
                    r.location,
                    m.item_name,
                    m.item_id,
                    r.restaurant_id
                FROM restaurants r
                JOIN menu m ON r.restaurant_id = m.restaurant_id
                WHERE m.item_name LIKE %s
            """, (search_term,))

            all_results = search_cursor.fetchall()

            final_results = []
            seen = set()

            for item in all_results:
                if item['restaurant_id'] not in seen:
                    final_results.append(item)
                    seen.add(item['restaurant_id'])
                if len(final_results) == 3:
                    break

            if len(final_results) < 3:
                for item in all_results:
                    if item not in final_results:
                        final_results.append(item)
                    if len(final_results) == 3:
                        break

            results = final_results

    # 🔥 MOST ORDERED
    cursor.execute("""
        SELECT 
            m.item_name,
            m.item_id,
            m.restaurant_id,
            SUM(oi.quantity) as total_orders
        FROM order_items oi
        JOIN menu m ON oi.item_id = m.item_id
        GROUP BY m.item_id, m.item_name, m.restaurant_id
        ORDER BY total_orders DESC
        LIMIT 3
    """)
    most_ordered = cursor.fetchall()

    # 🏆 FAMOUS RESTAURANTS
    cursor.execute("""
        SELECT 
            r.name,
            r.restaurant_id,
            SUM(oi.quantity) as total_orders
        FROM order_items oi
        JOIN menu m ON oi.item_id = m.item_id
        JOIN restaurants r ON m.restaurant_id = r.restaurant_id
        GROUP BY r.restaurant_id, r.name
        ORDER BY total_orders DESC
        LIMIT 3
    """)
    famous_restaurants = cursor.fetchall()

    return render_template(
        'index.html',
        results=results,
        query=query,
        most_ordered=most_ordered,
        famous_restaurants=famous_restaurants
    )
# ================= REGISTER =================
@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        name = request.form.get('name')
        email = request.form.get('email')
        password = request.form.get('password')

        cursor.execute(
            "INSERT INTO users (name, email, password) VALUES (%s, %s, %s)",
            (name, email, password)
        )
        db.commit()

        return redirect('/login')

    return render_template('register.html')

# ================= LOGIN =================
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')

        cursor.execute(
            """
            SELECT user_id,name,role
            FROM users
            WHERE email=%s AND password=%s
            """,
            (email, password)
        )
        user = cursor.fetchone()

        if user:
            session['user_id'] = user[0]
            session['user_name'] = user[1]
            session['role'] = user[2]

            session['clear_cart'] = True

            if user[2] == "admin":
                return redirect('/admin')
            if user[2] == "management":
                return redirect('/management')

            return redirect('/dashboard')
        else:
            return "Invalid credentials ❌"

    return render_template('login.html')

# ================= LOGOUT =================
@app.route('/logout')
def logout():
    session.clear()
    return redirect('/')

# ================= DASHBOARD =================
@app.route('/dashboard')
def dashboard():
    if 'user_id' not in session:
        return redirect('/login')

    user_id = session['user_id']

    # Favourite category
    cursor.execute("""
        SELECT i.category, COUNT(*) as freq
        FROM orders o
        JOIN order_items oi ON o.order_id = oi.order_id
        JOIN menu i ON oi.item_id = i.item_id
        WHERE o.user_id = %s
        GROUP BY i.category
        ORDER BY freq DESC
        LIMIT 1
    """, (user_id,))
    
    fav = cursor.fetchone()
    fav_category = fav[0] if fav else None

    # Personalized recommendation
    cursor.execute("""
    SELECT r.restaurant_id, r.name, r.location, SUM(oi.quantity) as freq
    FROM orders o
    JOIN order_items oi ON o.order_id = oi.order_id
    JOIN menu m ON oi.item_id = m.item_id
    JOIN restaurants r ON m.restaurant_id = r.restaurant_id
    WHERE o.user_id = %s
    GROUP BY r.restaurant_id
    ORDER BY freq DESC
    LIMIT 3
    """, (user_id,))

    recommended = cursor.fetchall()

    # New user fallback
    if not recommended:
        cursor.execute("""
            SELECT restaurant_id, name, location
            FROM restaurants
            ORDER BY RAND()
            LIMIT 4
        """)
        recommended = cursor.fetchall()

    # Our restaurants
    cursor.execute("""
        SELECT restaurant_id, name, location 
        FROM restaurants 
        ORDER BY name ASC 
        LIMIT 4
    """)
    our_restaurants = cursor.fetchall()

    return render_template(
        'dashboard.html',
        recommended=recommended,
        our_restaurants=our_restaurants,
        name=session['user_name'],
        fav_category=fav_category
    )

# ================= RECOMMEND =================
@app.route('/recommend')
def recommend():
    items = get_recommendations()
    return render_template('recommend.html', items=items)

# ================= RESTAURANTS =================
@app.route('/restaurants')
def restaurants():
    cursor.execute("SELECT * FROM restaurants")
    data = cursor.fetchall()
    return render_template('restaurants.html', restaurants=data)

# ================= MENU =================
@app.route('/menu/<int:restaurant_id>')
def menu(restaurant_id):
    cursor.execute(
        "SELECT * FROM menu WHERE restaurant_id=%s",
        (restaurant_id,)
    )
    items = cursor.fetchall()
    return render_template('menu.html', items=items)


# ================= SINGLE ORDER =================
@app.route('/order/<int:item_id>', methods=['POST'])
def order(item_id):
    try:
        # LOGIN CHECK
        if 'user_id' not in session:
            return {"message": "Not logged in"}, 401

        user_id = session['user_id']

        # ✅ STOCK VALIDATION
        cursor.execute("""
            SELECT stock
            FROM menu
            WHERE item_id=%s
        """,
        (item_id,))

        stock = cursor.fetchone()[0]

        if stock < 1:
            return {
                "message": "Item Out Of Stock"
            }, 400

        # CREATE ORDER
        cursor.execute(
            "INSERT INTO orders (user_id,status) VALUES (%s,'Pending')",
            (user_id,)
        )
        db.commit()

        order_id = cursor.lastrowid

        # ADD ITEM
        cursor.execute(
            "INSERT INTO order_items (order_id, item_id, quantity) VALUES (%s, %s, %s)",
            (order_id, item_id, 1)
        )

        # REDUCE STOCK
        cursor.execute("""
            UPDATE menu
            SET stock = stock - 1
            WHERE item_id = %s
        """,
        (item_id,))

        db.commit()

        return {"message": "Order placed successfully"}

    except Exception as e:
        print("Order Error:", e)
        return {"message": "Something went wrong"}, 500
    
# ================= CART ORDER =================
@app.route('/place_order', methods=['POST'])
def place_order():
    try:
        # LOGIN CHECK
        if 'user_id' not in session:
            return {"message": "Not logged in"}, 401

        data = request.get_json()
        cart = data.get('cart')

        # EMPTY CART CHECK
        if not cart or len(cart) == 0:
            return {"message": "Cart is empty"}, 400

        user_id = session['user_id']

        # GROUP ITEMS (quantity count)
        grouped = {}

        for item in cart:
            if item['id'] not in grouped:
                grouped[item['id']] = 1
            else:
                grouped[item['id']] += 1

        # ✅ STOCK VALIDATION
        for item_id, qty in grouped.items():

            cursor.execute("""
                SELECT stock
                FROM menu
                WHERE item_id=%s
            """,
            (item_id,))

            stock = cursor.fetchone()[0]

            if stock < qty:
                return {
                    "message": "Some items are out of stock"
                }, 400

        # CREATE ORDER
        cursor.execute(
            "INSERT INTO orders (user_id,status) VALUES (%s,'Pending')",
            (user_id,)
        )
        db.commit()

        order_id = cursor.lastrowid

        # INSERT ITEMS WITH QUANTITY
        for item_id, qty in grouped.items():

            cursor.execute(
                "INSERT INTO order_items (order_id, item_id, quantity) VALUES (%s, %s, %s)",
                (order_id, item_id, qty)
            )

            cursor.execute("""
                UPDATE menu
                SET stock = stock - %s
                WHERE item_id = %s
            """,
            (qty, item_id))

        db.commit()

        return {
            "message": "Order placed successfully",
            "order_id": order_id
        }

    except Exception as e:
        print("Cart Order Error:", e)
        return {"message": "Something went wrong"}, 500
    
# ================= RECIPE =================
@app.route('/recipe/<int:order_id>')
def recipe(order_id):

    import json, os

    base_dir = os.path.dirname(os.path.abspath(__file__))
    file_path = os.path.join(base_dir, "recipes.json")

    with open(file_path, "r", encoding="utf-8") as file:
        recipes = json.load(file)

    return render_template('recipe.html', recipes=recipes)


# ================= VIEW PREVIOUS ORDERS =================
@app.route('/orders')
def orders():
    if 'user_id' not in session:
        return redirect('/login')

    user_id = session['user_id']

    cursor.execute("""
        SELECT 
            o.order_id AS order_id,
            GROUP_CONCAT(m.item_name) AS items,
            GROUP_CONCAT(oi.quantity) AS qtys,
            SUM(m.price * oi.quantity) AS total,
            o.status
        FROM orders o
        JOIN order_items oi ON o.order_id = oi.order_id
        JOIN menu m ON oi.item_id = m.item_id
        WHERE o.user_id = %s
        GROUP BY o.order_id
        ORDER BY o.order_id DESC
    """, (user_id,))

    data = cursor.fetchall()
    return render_template('orders.html', orders=data)

# ================= ANALYTICS =================
@app.route('/analytics')
def analytics():
    if 'user_id' not in session:
        return redirect('/login')

    user_id = session['user_id']

    cursor.execute("SELECT COUNT(*) FROM users")
    total_users = cursor.fetchone()[0]

    cursor.execute(
        "SELECT COUNT(*) FROM orders WHERE user_id = %s",
        (user_id,)
    )
    total_orders = cursor.fetchone()[0]

    cursor.execute("""
    SELECT m.item_name, SUM(oi.quantity) as count
    FROM order_items oi
    JOIN orders o ON oi.order_id = o.order_id
    JOIN menu m ON oi.item_id = m.item_id
    WHERE o.user_id = %s
    GROUP BY oi.item_id
    ORDER BY count DESC
    LIMIT 3
""", (user_id,))
    
    popular_items = cursor.fetchall()

    return render_template(
        'analytics.html',
        users=total_users,
        orders=total_orders,
        popular_items=popular_items
    )
@app.route('/cart')
def cart():
    return render_template('cart.html')

# ================= Admin =================
@app.route('/admin')
def admin():

    if 'user_id' not in session:
        return redirect('/login')

    if session.get('role') != 'admin':
        return redirect('/dashboard')

    # Cards
    cursor.execute("SELECT COUNT(*) FROM users")
    total_users = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM restaurants")
    total_restaurants = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM menu")
    total_menu_items = cursor.fetchone()[0]

    cursor.execute("SELECT COUNT(*) FROM orders")
    total_orders = cursor.fetchone()[0]

    # Most Ordered Item
    cursor.execute("""
        SELECT
            m.item_name,
            SUM(oi.quantity) AS total
        FROM order_items oi
        JOIN menu m
        ON oi.item_id = m.item_id
        GROUP BY m.item_id
        ORDER BY total DESC
        LIMIT 3
    """)
    top_items = cursor.fetchall()

    # Top Restaurants
    cursor.execute("""
        SELECT
            r.name,
            SUM(oi.quantity) AS total
        FROM order_items oi
        JOIN menu m
        ON oi.item_id = m.item_id
        JOIN restaurants r
        ON m.restaurant_id = r.restaurant_id
        GROUP BY r.restaurant_id
        ORDER BY total DESC
        LIMIT 3
    """)
    top_restaurants = cursor.fetchall()

    # Top Categories
    cursor.execute("""
        SELECT
            m.category,
            SUM(oi.quantity) AS total
        FROM order_items oi
        JOIN menu m
        ON oi.item_id = m.item_id
        GROUP BY m.category
        ORDER BY total DESC
        LIMIT 3
    """)
    top_categories = cursor.fetchall()

    return render_template(
        'admin.html',
        users=total_users,
        restaurants=total_restaurants,
        menu_items=total_menu_items,
        orders=total_orders,
        top_items=top_items,
        top_restaurants=top_restaurants,
        top_categories=top_categories
    )
# ================= admin-Restraunt =================
@app.route('/admin/restaurants')
def admin_restaurants():

    if session.get('role') != 'admin':
        return redirect('/dashboard')

    cursor.execute("""
        SELECT restaurant_id,name,location
        FROM restaurants
        ORDER BY restaurant_id
    """)

    restaurants = cursor.fetchall()

    return render_template(
        'admin_restaurants.html',
        restaurants=restaurants
    )

# ================= ADD-RESTRAUNT =================

@app.route('/admin/add-restaurant', methods=['GET', 'POST'])
def add_restaurant():

    if session.get('role') != 'admin':
        return redirect('/dashboard')

    if request.method == 'POST':

        name = request.form.get('name')
        location = request.form.get('location')

        cursor.execute(
            """
            INSERT INTO restaurants(name,location)
            VALUES(%s,%s)
            """,
            (name, location)
        )

        db.commit()

        restaurant_id = cursor.lastrowid

        menu_folder = os.path.join(
            "static",
            "uploads",
            "menu",
            str(restaurant_id)
        )

        os.makedirs(menu_folder, exist_ok=True)

        image = request.files.get('image')

        if image and image.filename != "":

            image_path = os.path.join(
                "static",
                "uploads",
                "restaurants",
                f"{restaurant_id}.jpg"
            )
            image.save(image_path)          

        return redirect('/admin/restaurants')

    return render_template('add_restaurant.html')

# ================= ADMIN-DELETE_RESTRAUNT =================

@app.route('/admin/delete-restaurant/<int:id>')
def delete_restaurant(id):

    if session.get('role') != 'admin':
        return redirect('/dashboard')

    image_path = f"static/uploads/restaurants/{id}.jpg"

    if os.path.exists(image_path):
        os.remove(image_path)

    cursor.execute(
        "DELETE FROM menu WHERE restaurant_id=%s",
        (id,)
    )

    cursor.execute(
        "DELETE FROM restaurants WHERE restaurant_id=%s",
        (id,)
    )

    db.commit()

    return redirect('/admin/restaurants')

# ================= Admin-View Menu Management =================

@app.route('/admin/menu')
def admin_menu():

    if session.get('role') != 'admin':
        return redirect('/dashboard')

    cursor.execute("""
        SELECT
            m.item_id,
            m.item_name,
            m.price,
            m.category,
            r.name
        FROM menu m
        JOIN restaurants r
        ON m.restaurant_id = r.restaurant_id
        ORDER BY m.item_id
    """)

    items = cursor.fetchall()

    return render_template(
        'admin_menu.html',
        items=items
    )

# ================= Admin-Add menu  =================

@app.route('/admin/add-menu-item', methods=['GET', 'POST'])
def add_menu_item():

    if session.get('role') != 'admin':
        return redirect('/dashboard')

    if request.method == 'POST':

        restaurant_id = request.form.get('restaurant_id')
        item_name = request.form.get('item_name')
        price = request.form.get('price')
        category = request.form.get('category')

        cursor.execute(
            """
            INSERT INTO menu
            (restaurant_id,item_name,price,category)
            VALUES(%s,%s,%s,%s)
            """,
            (restaurant_id,item_name,price,category)
        )

        db.commit()

        item_id = cursor.lastrowid

        image = request.files.get('image')

        if image and image.filename != "":

            image_path = os.path.join(
                "static",
                "uploads",
                "menu",
                str(restaurant_id),
                f"{item_id}.jpg"
            )

            image.save(image_path)

        return redirect('/admin/menu')

    cursor.execute("""
        SELECT restaurant_id,name
        FROM restaurants
        ORDER BY name
    """)

    restaurants = cursor.fetchall()

    cursor.execute("""
        SELECT DISTINCT category
        FROM menu
        WHERE category IS NOT NULL
        ORDER BY category
    """)

    categories = cursor.fetchall()

    return render_template(
        'add_menu_item.html',
        restaurants=restaurants,
        categories=categories
    )

# ================= Edit Menu Items =================

@app.route('/admin/edit-menu-item/<int:item_id>',
           methods=['GET','POST'])
def edit_menu_item(item_id):

    if session.get('role') != 'admin':
        return redirect('/dashboard')

    cursor.execute("""
        SELECT
            item_id,
            restaurant_id,
            item_name,
            price,
            category
        FROM menu
        WHERE item_id=%s
    """,
    (item_id,))

    item = cursor.fetchone()

    if request.method == 'POST':

        item_name = request.form.get('item_name')
        price = request.form.get('price')
        category = request.form.get('category')

        cursor.execute("""
            UPDATE menu
            SET
                item_name=%s,
                price=%s,
                category=%s
            WHERE item_id=%s
        """,
        (
            item_name,
            price,
            category,
            item_id
        ))

        image = request.files.get('image')

        if image and image.filename != "":

            restaurant_id = item[1]

            image_path = os.path.join(
                "static",
                "uploads",
                "menu",
                str(restaurant_id),
                f"{item_id}.jpg"
            )

            image.save(image_path)

        db.commit()

        return redirect('/admin/menu')

    cursor.execute("""
        SELECT DISTINCT category
        FROM menu
        WHERE category IS NOT NULL
        ORDER BY category
    """)

    categories = cursor.fetchall()

    return render_template(
        'edit_menu_item.html',
        item=item,
        categories=categories
    )
# ================= EDIT RESTAURANTS ================

@app.route('/admin/edit-restaurant/<int:id>',
           methods=['GET','POST'])
def edit_restaurant(id):

    if session.get('role') != 'admin':
        return redirect('/dashboard')

    if request.method == 'POST':

        name = request.form.get('name')
        location = request.form.get('location')

        cursor.execute(
            """
            UPDATE restaurants
            SET name=%s,
                location=%s
            WHERE restaurant_id=%s
            """,
            (name, location, id)
        )

        image = request.files.get('image')

        if image and image.filename != "":

            image_path = os.path.join(
                "static",
                "uploads",
                "restaurants",
                f"{id}.jpg"
            )

            image.save(image_path)

        db.commit()

        return redirect('/admin/restaurants')

    cursor.execute(
        """
        SELECT *
        FROM restaurants
        WHERE restaurant_id=%s
        """,
        (id,)
    )

    restaurant = cursor.fetchone()

    return render_template(
        'edit_restaurant.html',
        restaurant=restaurant
    )

# ================= Delete Menu items =================
@app.route('/admin/delete-menu-item/<int:item_id>')
def delete_menu_item(item_id):

    if session.get('role') != 'admin':
        return redirect('/dashboard')

    cursor.execute("""
        SELECT restaurant_id
        FROM menu
        WHERE item_id=%s
    """, (item_id,))

    result = cursor.fetchone()

    if result:

        restaurant_id = result[0]

        image_path = os.path.join(
            "static",
            "uploads",
            "menu",
            str(restaurant_id),
            f"{item_id}.jpg"
        )

        if os.path.exists(image_path):
            os.remove(image_path)

        cursor.execute(
            "DELETE FROM menu WHERE item_id=%s",
            (item_id,)
        )

        db.commit()

    return redirect('/admin/menu')


# ================= MANAGEMENT =================
@app.route('/management')
def management():

    if 'user_id' not in session:
        return redirect('/login')

    if session.get('role') != 'management':
        return redirect('/dashboard')
    
    cursor.execute("""
        SELECT COUNT(*)
        FROM orders
    """)

    total_orders = cursor.fetchone()[0]

    cursor.execute("""
        SELECT COUNT(*)
        FROM orders
        WHERE status='Pending'
    """)
    pending = cursor.fetchone()[0]

    cursor.execute("""
        SELECT COUNT(*)
        FROM orders
        WHERE status='Preparing'
    """)
    preparing = cursor.fetchone()[0]

    cursor.execute("""
        SELECT COUNT(*)
        FROM orders
        WHERE status='Out for Delivery'
    """)
    out_for_delivery = cursor.fetchone()[0]

    cursor.execute("""
        SELECT COUNT(*)
        FROM orders
        WHERE status='Delivered'
    """)
    delivered = cursor.fetchone()[0]

    return render_template(
        'management.html',
        total_orders=total_orders,
        pending=pending,
        preparing=preparing,
        out_for_delivery=out_for_delivery,
        delivered=delivered
    )

# ================= MANAGEMENT Orders Page =================
@app.route('/management/orders')
def management_orders():

    if 'user_id' not in session:
        return redirect('/login')

    if session.get('role') != 'management':
        return redirect('/dashboard')

    cursor.execute("""
        SELECT
            o.order_id,
            u.name,
            GROUP_CONCAT(
                CONCAT(
                    m.item_name,
                    ' (',
                    oi.quantity,
                    ')'
                )
                SEPARATOR ', '
            ) AS items,
            o.order_date,
            o.status

        FROM orders o

        JOIN users u
            ON o.user_id = u.user_id

        JOIN order_items oi
            ON o.order_id = oi.order_id

        JOIN menu m
            ON oi.item_id = m.item_id

        GROUP BY
            o.order_id

        ORDER BY
            o.order_id DESC
    """)

    orders = cursor.fetchall()

    return render_template(
        'management_orders.html',
        orders=orders
    )

# ================= Management order status updation =================
@app.route('/management/update-order/<int:order_id>',
           methods=['POST'])
def update_order_status(order_id):

    if session.get('role') != 'management':
        return redirect('/dashboard')

    status = request.form.get('status')

    allowed_status = [
        "Pending",
        "Preparing",
        "Out for Delivery",
        "Delivered"
    ]

    if status not in allowed_status:
        return redirect('/management/orders')

    cursor.execute("""
        UPDATE orders
        SET status=%s
        WHERE order_id=%s
    """,
    (status, order_id))

    db.commit()

    return redirect('/management/orders')

# ================= STOCK MANAGEMENT =================
@app.route('/management/stock')
def management_stock():

    if 'user_id' not in session:
        return redirect('/login')

    if session.get('role') != 'management':
        return redirect('/dashboard')

    cursor.execute("""
        SELECT
            item_id,
            item_name,
            category,
            stock
        FROM menu
        ORDER BY item_name
    """)

    items = cursor.fetchall()

    return render_template(
        'management_stock.html',
        items=items
    )

# ================= UPDATE STOCK =================
@app.route('/management/update-stock/<int:item_id>',
           methods=['POST'])
def update_stock(item_id):

    if session.get('role') != 'management':
        return redirect('/dashboard')

    stock = request.form.get('stock')

    cursor.execute("""
        UPDATE menu
        SET stock=%s
        WHERE item_id=%s
    """,
    (stock, item_id))

    db.commit()

    return redirect('/management/stock')


# ================= RUN =================
if __name__ == '__main__':
    app.run(debug=True)
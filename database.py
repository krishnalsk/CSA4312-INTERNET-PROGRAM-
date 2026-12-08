"""MySQL connection helpers, table creation, migrations and demonstration catalog data.

Change the settings below (or set environment variables) to match your MySQL server.
"""
import os
import re
import sqlite3
import tempfile
import mysql.connector
from werkzeug.security import generate_password_hash

DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", "3306")),
    "user": os.getenv("DB_USER", "root"),
    "password": os.getenv("DB_PASSWORD", ""),
}
DB_NAME = os.getenv("DB_NAME", "office_equipment_db")
_BACKEND = None


def _sqlite_path():
    custom = os.getenv("SQLITE_PATH")
    if custom:
        return custom
    return os.path.join(tempfile.gettempdir(), f"{DB_NAME}.db")


def _use_sqlite():
    global _BACKEND
    if _BACKEND is not None:
        return _BACKEND == "sqlite"
    engine = os.getenv("DB_ENGINE", "").lower()
    if engine == "sqlite" or (os.getenv("VERCEL") and not os.getenv("DB_HOST")):
        _BACKEND = "sqlite"
        return True
    try:
        conn = mysql.connector.connect(connection_timeout=2, **DB_CONFIG)
        conn.close()
        _BACKEND = "mysql"
        return False
    except Exception:
        _BACKEND = "sqlite"
        return True


def _translate_ddl(sql):
    sql = sql.replace("INT AUTO_INCREMENT PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
    sql = sql.replace("ENGINE=InnoDB", "")
    sql = re.sub(r"UNIQUE KEY \w+ ", "UNIQUE ", sql)
    sql = re.sub(r"DECIMAL\([^)]+\)", "REAL", sql)
    sql = sql.replace("DOUBLE", "REAL")
    sql = sql.replace("TINYINT(1)", "INTEGER").replace("TINYINT", "INTEGER")
    return sql


def _translate_sql(sql):
    sql = sql.replace("%s", "?")
    sql = sql.replace("INSERT IGNORE INTO", "INSERT OR IGNORE INTO")
    sql = sql.replace("LEAST(", "MIN(").replace("GREATEST(", "MAX(")
    sql = re.sub(
        r"ON DUPLICATE KEY UPDATE\s+quantity\s*=\s*MIN\(20,\s*quantity\s*\+\s*VALUES\(quantity\)\)",
        "ON CONFLICT(user_id, product_id) DO UPDATE SET quantity = MIN(20, cart_items.quantity + excluded.quantity)",
        sql,
        flags=re.IGNORECASE,
    )
    sql = re.sub(
        r"ON DUPLICATE KEY UPDATE\s+quantity\s*=\s*quantity\s*\+\s*VALUES\(quantity\)",
        "ON CONFLICT(user_id, product_id) DO UPDATE SET quantity = cart_items.quantity + excluded.quantity",
        sql,
        flags=re.IGNORECASE,
    )
    return sql


def get_connection():
    if _use_sqlite():
        conn = sqlite3.connect(_sqlite_path(), timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn
    return mysql.connector.connect(database=DB_NAME, **DB_CONFIG)


def query(sql, params=None, one=False, commit=False):
    """Run one SQL statement.
    SELECT  -> list of dicts (or one dict when one=True)
    commit=True (INSERT/UPDATE/DELETE) -> returns the last inserted id
    """
    is_sqlite = _use_sqlite()
    conn = get_connection()
    cur = conn.cursor() if is_sqlite else conn.cursor(dictionary=True)
    try:
        exec_sql = _translate_sql(sql) if is_sqlite else sql
        cur.execute(exec_sql, params or ())
        if commit:
            conn.commit()
            return cur.lastrowid
        rows = [dict(r) for r in cur.fetchall()] if is_sqlite else cur.fetchall()
        if one:
            return rows[0] if rows else None
        return rows
    finally:
        cur.close()
        conn.close()


# ----------------------------------------------------------------------------
# TABLES
# ----------------------------------------------------------------------------
TABLES = [
    """CREATE TABLE IF NOT EXISTS users (
        id INT AUTO_INCREMENT PRIMARY KEY,
        name VARCHAR(100) NOT NULL,
        email VARCHAR(120) NOT NULL UNIQUE,
        password_hash VARCHAR(255) NOT NULL,
        phone VARCHAR(20) DEFAULT '',
        address TEXT,
        pincode VARCHAR(10) DEFAULT '',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS admins (
        id INT AUTO_INCREMENT PRIMARY KEY,
        username VARCHAR(50) NOT NULL UNIQUE,
        password_hash VARCHAR(255) NOT NULL
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS categories (
        id INT AUTO_INCREMENT PRIMARY KEY,
        name VARCHAR(80) NOT NULL UNIQUE,
        slug VARCHAR(40) NOT NULL,
        icon VARCHAR(10),
        description VARCHAR(255)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS products (
        id INT AUTO_INCREMENT PRIMARY KEY,
        category_id INT NOT NULL,
        name VARCHAR(150) NOT NULL,
        brand VARCHAR(60) NOT NULL,
        price DECIMAL(10,2) NOT NULL,
        mrp DECIMAL(10,2) DEFAULT NULL,
        stock INT NOT NULL DEFAULT 15,
        rating DECIMAL(3,2) NOT NULL DEFAULT 4.30,
        review_count INT NOT NULL DEFAULT 18,
        is_bestseller TINYINT(1) NOT NULL DEFAULT 0,
        is_trending TINYINT(1) NOT NULL DEFAULT 0,
        specs TEXT NOT NULL,
        description TEXT,
        performance TINYINT NOT NULL,
        reliability TINYINT NOT NULL,
        energy_efficiency TINYINT NOT NULL,
        warranty_months INT NOT NULL,
        image VARCHAR(150),
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (category_id) REFERENCES categories(id)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS requirements (
        id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        category_id INT NOT NULL,
        budget DECIMAL(12,2) NOT NULL,
        quantity INT NOT NULL,
        preferred_brand VARCHAR(60),
        required_specs TEXT,
        w_price TINYINT NOT NULL,
        w_performance TINYINT NOT NULL,
        w_reliability TINYINT NOT NULL,
        w_energy TINYINT NOT NULL,
        w_warranty TINYINT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (category_id) REFERENCES categories(id)
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS recommendations (
        id INT AUTO_INCREMENT PRIMARY KEY,
        requirement_id INT NOT NULL,
        product_id INT NOT NULL,
        topsis_score DOUBLE NOT NULL,
        cosine_score DOUBLE NOT NULL,
        hybrid_score DOUBLE NOT NULL,
        rank_position INT NOT NULL,
        matched_specs VARCHAR(255),
        reason TEXT,
        FOREIGN KEY (requirement_id) REFERENCES requirements(id) ON DELETE CASCADE,
        FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS comparisons (
        id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        product1_id INT NOT NULL,
        product2_id INT NOT NULL,
        product3_id INT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (product1_id) REFERENCES products(id) ON DELETE CASCADE,
        FOREIGN KEY (product2_id) REFERENCES products(id) ON DELETE CASCADE,
        FOREIGN KEY (product3_id) REFERENCES products(id) ON DELETE CASCADE
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS cart_items (
        id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        product_id INT NOT NULL,
        quantity INT NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE KEY uq_cart_user_product (user_id, product_id),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS wishlist_items (
        id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        product_id INT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        UNIQUE KEY uq_wish_user_product (user_id, product_id),
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS orders (
        id INT AUTO_INCREMENT PRIMARY KEY,
        user_id INT NOT NULL,
        order_number VARCHAR(30) NOT NULL UNIQUE,
        total_amount DECIMAL(12,2) NOT NULL,
        status VARCHAR(30) NOT NULL DEFAULT 'Confirmed',
        shipping_name VARCHAR(100) NOT NULL,
        shipping_phone VARCHAR(20) NOT NULL,
        shipping_address TEXT NOT NULL,
        shipping_pincode VARCHAR(10) NOT NULL,
        payment_method VARCHAR(40) NOT NULL DEFAULT 'Cash on Delivery',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS order_items (
        id INT AUTO_INCREMENT PRIMARY KEY,
        order_id INT NOT NULL,
        product_id INT NOT NULL,
        product_name VARCHAR(150) NOT NULL,
        unit_price DECIMAL(10,2) NOT NULL,
        quantity INT NOT NULL,
        FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE,
        FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
    ) ENGINE=InnoDB""",
    """CREATE TABLE IF NOT EXISTS reviews (
        id INT AUTO_INCREMENT PRIMARY KEY,
        product_id INT NOT NULL,
        user_id INT NULL,
        reviewer_name VARCHAR(100) NOT NULL,
        rating TINYINT NOT NULL,
        comment TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
    ) ENGINE=InnoDB""",
]

CATEGORIES = [
    ("Laptops", "laptops", "💻", "Portable computers for office staff and managers"),
    ("Desktops", "desktops", "🖥️", "Workstations and all-in-one PCs for fixed desks"),
    ("Printers", "printers", "🖨️", "Laser and ink tank printers, single and multifunction"),
    ("Monitors", "monitors", "🖵", "Office displays from 24 inch FHD to 4K"),
    ("Projectors", "projectors", "📽️", "Projectors for meeting rooms and training halls"),
    ("Scanners", "scanners", "📠", "Flatbed and document scanners"),
    ("Keyboards and Mouse", "keyboards", "⌨️", "Keyboard and mouse sets and combos"),
    ("Networking Equipment", "networking", "🌐", "Routers, switches and access points"),
    ("Office Furniture", "furniture", "🪑", "Ergonomic office chairs and modular workstations"),
]

# category, name, brand, price(INR), specs, performance, reliability, energy, warranty(months), description
# Demonstration catalog data for academic/e-commerce prototype
PRODUCTS = [
    ("Laptops", "Dell Inspiron 15 3520", "Dell", 42990, "Intel Core i5 12th Gen, 8GB RAM, 512GB SSD, 15.6 inch FHD, Windows 11", 6, 7, 6, 12, "Reliable everyday laptop for office work."),
    ("Laptops", "HP Pavilion 14", "HP", 58990, "Intel Core i5 13th Gen, 16GB RAM, 512GB SSD, 14 inch FHD, Windows 11", 7, 7, 7, 12, "Slim laptop with 16GB RAM for multitasking."),
    ("Laptops", "Lenovo ThinkPad E14", "Lenovo", 72990, "Intel Core i7 13th Gen, 16GB RAM, 1TB SSD, 14 inch FHD, Windows 11 Pro", 8, 9, 7, 36, "Business laptop with a strong keyboard and 3 year warranty."),
    ("Laptops", "ASUS Vivobook 15", "ASUS", 38990, "AMD Ryzen 5, 8GB RAM, 512GB SSD, 15.6 inch FHD, Windows 11", 6, 6, 6, 12, "Budget friendly laptop for general office tasks."),
    ("Laptops", "Acer Aspire 5", "Acer", 46990, "Intel Core i5 12th Gen, 16GB RAM, 512GB SSD, 15.6 inch FHD", 7, 6, 6, 12, "Good value laptop with 16GB RAM."),
    ("Laptops", "Apple MacBook Air M2", "Apple", 99900, "Apple M2 chip, 8GB RAM, 256GB SSD, 13.6 inch Retina, macOS", 9, 9, 10, 12, "Premium, fanless and very energy efficient."),
    ("Laptops", "HP ProBook 450 G10", "HP", 68990, "Intel Core i5 13th Gen, 16GB RAM, 512GB SSD, 15.6 inch FHD, Windows 11 Pro", 7, 8, 7, 36, "Business laptop with 3 year warranty and spill resistant keyboard."),
    ("Laptops", "Dell Latitude 5440", "Dell", 84990, "Intel Core i5 13th Gen, 16GB RAM, 512GB SSD, 14 inch FHD, Windows 11 Pro", 8, 9, 8, 36, "Enterprise 14 inch laptop built for durability and security."),
    ("Laptops", "Lenovo ThinkBook 15 G5", "Lenovo", 51990, "AMD Ryzen 5 7530U, 16GB RAM, 512GB SSD, 15.6 inch FHD, Windows 11", 7, 7, 7, 12, "Value business laptop with 16GB RAM and numeric keypad."),
    ("Desktops", "HP Pro Tower 280 G9", "HP", 52990, "Intel Core i5 12th Gen, 8GB RAM, 512GB SSD, Windows 11, Keyboard and Mouse", 6, 8, 6, 36, "Business desktop with 3 year onsite warranty."),
    ("Desktops", "Dell OptiPlex 3000", "Dell", 49990, "Intel Core i3 12th Gen, 8GB RAM, 256GB SSD, Windows 11 Pro", 5, 8, 6, 36, "Compact and dependable office desktop."),
    ("Desktops", "Lenovo ThinkCentre M70s", "Lenovo", 64990, "Intel Core i7 12th Gen, 16GB RAM, 512GB SSD, Windows 11 Pro", 8, 8, 6, 36, "High performance small form factor desktop."),
    ("Desktops", "Apple iMac 24 M1", "Apple", 129900, "Apple M1 chip, 8GB RAM, 256GB SSD, 24 inch 4.5K Retina display", 8, 9, 9, 12, "All-in-one desktop with a built-in 4.5K display."),
    ("Desktops", "Dell OptiPlex 7010 SFF", "Dell", 62990, "Intel Core i5 13th Gen, 16GB RAM, 512GB SSD, Windows 11 Pro", 8, 9, 7, 36, "Small form factor business desktop for heavy office workloads."),
    ("Desktops", "HP EliteDesk 800 G9 Mini", "HP", 74990, "Intel Core i7 13th Gen, 16GB RAM, 512GB SSD, Windows 11 Pro, compact mini PC", 9, 9, 8, 36, "Ultra-compact enterprise mini desktop with high performance."),
    ("Desktops", "Lenovo IdeaCentre AIO 3", "Lenovo", 57990, "Intel Core i5 13th Gen, 16GB RAM, 512GB SSD, 23.8 inch FHD all-in-one, Windows 11", 7, 7, 7, 12, "Space-saving 23.8 inch all-in-one PC for reception and desks."),
    ("Printers", "HP LaserJet Pro M126nw", "HP", 19990, "Monochrome laser multifunction, print scan copy, WiFi, 20 ppm", 6, 7, 6, 12, "Network ready mono laser multifunction printer."),
    ("Printers", "Canon PIXMA G3010", "Canon", 14990, "Color inkjet ink tank, print scan copy, WiFi, 8.8 ipm", 5, 7, 7, 12, "Low cost per page ink tank printer."),
    ("Printers", "Epson EcoTank L3250", "Epson", 16990, "Color ink tank multifunction, print scan copy, WiFi, 10 ppm", 6, 7, 8, 12, "Efficient ink tank printer with WiFi."),
    ("Printers", "Brother HL-L2321D", "Brother", 11990, "Monochrome laser, auto duplex printing, 30 ppm, USB", 7, 8, 7, 12, "Fast duplex mono laser printer."),
    ("Printers", "Canon imageCLASS MF244dw", "Canon", 28990, "Monochrome laser multifunction, auto duplex, WiFi, ADF, 28 ppm", 8, 8, 6, 12, "Busy office multifunction printer with ADF."),
    ("Printers", "HP Smart Tank 580", "HP", 18490, "Color ink tank multifunction, print scan copy, WiFi, 12 ppm", 6, 7, 8, 12, "Wireless color ink tank printer for small offices."),
    ("Printers", "Brother DCP-L2541DW", "Brother", 24990, "Monochrome laser multifunction, auto duplex, WiFi, ADF, 30 ppm", 8, 9, 7, 12, "Heavy duty laser all-in-one with automatic document feeder."),
    ("Printers", "Epson WorkForce Pro WF-C5890", "Epson", 34990, "Color business inkjet multifunction, auto duplex, WiFi, Ethernet, 25 ppm", 9, 8, 9, 12, "High-speed low-power color printer for workgroups."),
    ("Monitors", "Dell P2422H", "Dell", 15990, "24 inch FHD IPS, 60Hz, HDMI, DisplayPort, height adjustable", 6, 8, 7, 36, "Professional monitor with an adjustable stand."),
    ("Monitors", "LG 24MP60G", "LG", 11490, "24 inch FHD IPS, 75Hz, HDMI, DisplayPort, AMD FreeSync", 6, 7, 7, 36, "Affordable 75Hz IPS display."),
    ("Monitors", "Samsung S27R350", "Samsung", 14990, "27 inch FHD IPS, 75Hz, HDMI, VGA, eye saver mode", 6, 7, 6, 36, "Large 27 inch screen for spreadsheets."),
    ("Monitors", "BenQ GW2480", "BenQ", 12490, "24 inch FHD IPS, 60Hz, HDMI, DisplayPort, flicker free, eye care", 6, 8, 8, 36, "Eye care monitor for long working hours."),
    ("Monitors", "LG 27UP600 4K", "LG", 31990, "27 inch 4K UHD IPS, 60Hz, HDMI, DisplayPort, HDR10", 9, 8, 6, 36, "Sharp 4K display for design and analysis work."),
    ("Monitors", "Dell UltraSharp U2723QE", "Dell", 54990, "27 inch 4K UHD IPS Black, USB-C hub 90W, HDMI, DisplayPort, height adjustable", 10, 9, 8, 36, "Flagship 4K monitor with built-in USB-C docking hub."),
    ("Monitors", "HP E24 G5", "HP", 16490, "24 inch FHD IPS, 75Hz, HDMI, DisplayPort, height adjustable, eye ease", 7, 8, 8, 36, "Ergonomic 24 inch business monitor with low blue light."),
    ("Monitors", "ASUS ProArt PA278QV", "ASUS", 29990, "27 inch QHD 2560x1440 IPS, 75Hz, HDMI, DisplayPort, 100% sRGB, ergonomic stand", 9, 8, 7, 36, "Color-calibrated QHD display for creative and engineering teams."),
    ("Projectors", "Epson EB-X06", "Epson", 38990, "3600 lumens, XGA 1024x768, HDMI, VGA, 3LCD", 6, 8, 6, 24, "Bright and reliable meeting room projector."),
    ("Projectors", "BenQ MS550", "BenQ", 33990, "3600 lumens, SVGA 800x600, HDMI, VGA, SmartEco", 5, 8, 7, 36, "Energy saving projector with 3 year warranty."),
    ("Projectors", "ViewSonic PA503W", "ViewSonic", 36990, "3800 lumens, WXGA 1280x800, HDMI, VGA, long lamp life", 7, 7, 6, 36, "Widescreen projector with long lamp life."),
    ("Projectors", "Acer X1629HK", "Acer", 42990, "4500 lumens, full HD 1080p, HDMI, VGA, DLP", 8, 6, 5, 24, "Full HD projector for large halls."),
    ("Projectors", "Epson EB-FH06", "Epson", 54990, "3500 lumens, Full HD 1080p, HDMI, VGA, 3LCD", 8, 9, 7, 24, "Sharp Full HD 3LCD projector for conference rooms."),
    ("Projectors", "BenQ MH560", "BenQ", 49990, "3800 lumens, Full HD 1080p, dual HDMI, VGA, SmartEco, DLP", 8, 8, 8, 36, "Bright Full HD meeting room projector with SmartEco power saving."),
    ("Scanners", "Canon CanoScan LiDE 300", "Canon", 7990, "A4 flatbed scanner, 2400 dpi, USB powered, color", 5, 7, 8, 12, "Slim USB powered flatbed scanner."),
    ("Scanners", "Epson DS-530 II", "Epson", 38990, "A4 sheet-fed document scanner, duplex, ADF 50 sheets, 600 dpi, USB", 8, 9, 6, 12, "High volume duplex document scanner."),
    ("Scanners", "Brother ADS-2200", "Brother", 24990, "A4 desktop document scanner, duplex, ADF 50 sheets, 600 dpi, USB", 7, 8, 7, 12, "Fast desktop document scanner."),
    ("Scanners", "HP ScanJet Pro 2600 f1", "HP", 29990, "A4 flatbed and ADF sheet-fed scanner, duplex, ADF 60 sheets, 1200 dpi, 25 ppm, USB", 8, 8, 7, 12, "Versatile flatbed + ADF scanner for invoices and ID cards."),
    ("Scanners", "Fujitsu ScanSnap iX1600", "Fujitsu", 44990, "A4 duplex document scanner, ADF 50 sheets, WiFi, touchscreen, 40 ppm, 600 dpi", 9, 9, 7, 12, "High-speed wireless touchscreen document scanner."),
    ("Keyboards and Mouse", "Logitech MK270 Combo", "Logitech", 1495, "Wireless keyboard and mouse combo, 2.4GHz, spill resistant, 24 month battery", 5, 8, 8, 36, "Popular and durable wireless combo."),
    ("Keyboards and Mouse", "Dell KM3322W", "Dell", 2999, "Wireless keyboard and mouse combo, 2.4GHz, multimedia keys, silent keys", 6, 8, 8, 36, "Quiet wireless set for shared offices."),
    ("Keyboards and Mouse", "HP 230 Combo", "HP", 1999, "Wireless keyboard and mouse combo, 2.4GHz, compact, 16 month battery", 5, 7, 8, 12, "Compact wireless keyboard and mouse."),
    ("Keyboards and Mouse", "Logitech MX Keys S Combo", "Logitech", 15995, "Wireless backlit keyboard and MX Master mouse, Bluetooth, USB-C rechargeable", 9, 9, 8, 12, "Premium set for power users."),
    ("Keyboards and Mouse", "Logitech MK850 Performance", "Logitech", 7995, "Wireless multi-device keyboard and mouse combo, Bluetooth, 2.4GHz, cushioned palm rest", 8, 9, 8, 12, "Ergonomic multi-device combo for switching between laptop and desktop."),
    ("Keyboards and Mouse", "Microsoft Bluetooth Desktop", "Microsoft", 4499, "Wireless slim keyboard and Bluetooth mouse, 24 month battery, quiet keys", 6, 8, 8, 12, "Clean wireless Bluetooth desk set without needing a USB dongle."),
    ("Networking Equipment", "TP-Link Archer C6 AC1200", "TP-Link", 2799, "Dual band WiFi router, AC1200, 4 gigabit ports, 5 antennas", 6, 7, 7, 36, "Dependable dual band office router."),
    ("Networking Equipment", "D-Link DGS-1008A", "D-Link", 1599, "8 port gigabit unmanaged switch, plug and play, metal case", 6, 8, 9, 60, "Simple and reliable 8 port switch."),
    ("Networking Equipment", "Netgear GS308", "Netgear", 2199, "8 port gigabit unmanaged switch, plug and play, desktop", 6, 9, 9, 60, "Trusted 8 port gigabit switch."),
    ("Networking Equipment", "Cisco CBS110-16T", "Cisco", 12999, "16 port gigabit unmanaged switch, rack mountable, lifetime warranty", 8, 9, 8, 60, "Rack mountable 16 port switch for server rooms."),
    ("Networking Equipment", "Ubiquiti UniFi U6 Lite", "Ubiquiti", 11999, "WiFi 6 access point, dual band AX1500, PoE powered, ceiling mount", 8, 8, 8, 12, "WiFi 6 ceiling access point for offices."),
    ("Networking Equipment", "TP-Link TL-SG1016D", "TP-Link", 5499, "16 port gigabit unmanaged switch, metal case, desktop or rackmount, energy efficient", 7, 8, 9, 36, "Cost-effective 16 port gigabit switch for growing teams."),
    ("Networking Equipment", "Cisco Catalyst 1200-24T", "Cisco", 24999, "24 port gigabit smart managed switch, rack mountable, VLAN QoS", 9, 10, 8, 60, "Enterprise 24 port managed switch with VLAN and QoS support."),
    ("Networking Equipment", "ASUS RT-AX55", "ASUS", 6999, "Dual band WiFi 6 router, AX1800, 4 gigabit LAN ports, WPA3, AiMesh", 8, 8, 7, 36, "Fast WiFi 6 office router with WPA3 security."),
    ("Office Furniture", "Featherlite Astro Mesh Chair", "Featherlite", 12490, "Ergonomic high-back mesh office chair, lumbar support, adjustable armrests, 3 year warranty", 8, 9, 9, 36, "Breathable ergonomic mesh chair designed for 8+ hour office shifts."),
    ("Office Furniture", "Green Soul Jupiter Superb", "Green Soul", 9990, "High-back ergonomic office chair, 2D armrests, tilt lock, heavy-duty metal base", 7, 8, 9, 36, "Popular ergonomic office chair with adjustable lumbar support."),
    ("Office Furniture", "Godrej Interio Motion Desk", "Godrej", 28990, "Height-adjustable electric standing office desk, 120x60 cm engineered wood top, steel frame", 9, 9, 8, 36, "Sit-stand workstation desk for modern corporate offices."),
]


def product_image(category, name):
    """Return a realistic device image filename matching the product type."""
    low = name.lower()
    if category == "Laptops":
        if any(k in low for k in ("macbook", "pavilion", "vivobook", "aspire")):
            return "laptop_ultrabook.jpg"
        return "laptop_business.jpg"
    if category == "Desktops":
        if any(k in low for k in ("imac", "aio")):
            return "desktop_aio.jpg"
        return "desktop_tower.jpg"
    if category == "Printers":
        if any(k in low for k in ("pixma", "ecotank", "smart tank", "workforce")):
            return "printer_inktank.jpg"
        return "printer_laser.jpg"
    if category == "Monitors":
        if any(k in low for k in ("4k", "u2723qe", "proart")):
            return "monitor_4k.jpg"
        return "monitor_office.jpg"
    if category == "Office Furniture":
        if "desk" in low:
            return "furniture_desk.jpg"
        return "furniture_chair.jpg"
    return {
        "Projectors": "projector_office.jpg",
        "Scanners": "scanner_doc.jpg",
        "Keyboards and Mouse": "keyboard_mouse.jpg",
        "Networking Equipment": "networking_gear.jpg",
    }.get(category, "laptop_business.jpg")


def _demo_metrics(idx, price, perf, rel):
    """Deterministic demonstration MRP, stock, rating, and flags for seeded products."""
    discount_pct = [12, 15, 10, 18, 8, 0, 14, 20][idx % 8]
    mrp = round(price / (1 - discount_pct / 100) / 10) * 10 if discount_pct else None
    stock = [18, 12, 24, 9, 30, 6, 15, 22][idx % 8]
    rating = round(min(4.9, 3.8 + (perf + rel) * 0.055), 2)
    review_count = 14 + (idx * 7) % 140
    is_bestseller = 1 if (perf >= 8 and rel >= 8) or idx % 6 == 0 else 0
    is_trending = 1 if idx % 5 == 1 or perf >= 9 else 0
    return mrp, stock, rating, review_count, is_bestseller, is_trending


def _ensure_column(cur, table, column, definition):
    if _use_sqlite():
        cur.execute(f"PRAGMA table_info({table})")
        cols = {row[1] for row in cur.fetchall()}
        if column not in cols:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {_translate_ddl(definition)}")
        return
    cur.execute(
        """SELECT COUNT(*) FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND COLUMN_NAME=%s""",
        (DB_NAME, table, column),
    )
    if cur.fetchone()[0] == 0:
        try:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        except mysql.connector.errors.ProgrammingError as err:
            if err.errno != 1060:
                raise


def init_db():
    """Create the database, tables, migrations and sample data (safe to run many times)."""
    is_sqlite = _use_sqlite()
    if not is_sqlite:
        conn = mysql.connector.connect(**DB_CONFIG)
        cur = conn.cursor()
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{DB_NAME}` CHARACTER SET utf8mb4")
        conn.commit()
        cur.close()
        conn.close()

    conn = get_connection()
    cur = conn.cursor()
    for sql in TABLES:
        cur.execute(_translate_ddl(sql) if is_sqlite else sql)

    # Non-breaking column migrations for existing databases
    _ensure_column(cur, "users", "phone", "VARCHAR(20) DEFAULT ''")
    _ensure_column(cur, "users", "address", "TEXT")
    _ensure_column(cur, "users", "pincode", "VARCHAR(10) DEFAULT ''")
    _ensure_column(cur, "products", "mrp", "DECIMAL(10,2) DEFAULT NULL")
    _ensure_column(cur, "products", "stock", "INT NOT NULL DEFAULT 15")
    _ensure_column(cur, "products", "rating", "DECIMAL(3,2) NOT NULL DEFAULT 4.30")
    _ensure_column(cur, "products", "review_count", "INT NOT NULL DEFAULT 18")
    _ensure_column(cur, "products", "is_bestseller", "TINYINT(1) NOT NULL DEFAULT 0")
    _ensure_column(cur, "products", "is_trending", "TINYINT(1) NOT NULL DEFAULT 0")

    # Seed categories (insert any missing categories)
    cur.execute("SELECT name FROM categories")
    existing_cats = {r[0] for r in cur.fetchall()}
    missing_cats = [c for c in CATEGORIES if c[0] not in existing_cats]
    if missing_cats:
        sql = "INSERT INTO categories (name, slug, icon, description) VALUES (%s,%s,%s,%s)"
        cur.executemany(_translate_sql(sql) if is_sqlite else sql, missing_cats)

    cur.execute("SELECT COUNT(*) FROM admins")
    if cur.fetchone()[0] == 0:
        sql = "INSERT INTO admins (username, password_hash) VALUES (%s,%s)"
        cur.execute(_translate_sql(sql) if is_sqlite else sql, ("admin", generate_password_hash("admin123")))

    cur.execute("SELECT name, image, mrp FROM products")
    existing = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
    cur.execute("SELECT name, id FROM categories")
    cat_ids = dict(cur.fetchall())

    rows = []
    for idx, p in enumerate(PRODUCTS):
        if p[1] not in existing:
            mrp, stock, rating, rev_cnt, best, trend = _demo_metrics(idx, p[3], p[5], p[6])
            rows.append((
                cat_ids[p[0]], p[1], p[2], p[3], mrp, stock, rating, rev_cnt,
                best, trend, p[4], p[9], p[5], p[6], p[7], p[8], product_image(p[0], p[1]),
            ))
    if rows:
        sql = """INSERT INTO products (category_id, name, brand, price, mrp, stock, rating,
                 review_count, is_bestseller, is_trending, specs, description,
                 performance, reliability, energy_efficiency, warranty_months, image)
                 VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""
        cur.executemany(_translate_sql(sql) if is_sqlite else sql, rows)

    # Backfill demo metrics & images on existing rows that don't have mrp set yet
    for idx, p in enumerate(PRODUCTS):
        if p[1] in existing:
            img, mrp_val = existing[p[1]]
            if not img or img.endswith(".svg"):
                sql = "UPDATE products SET image=%s WHERE name=%s"
                cur.execute(_translate_sql(sql) if is_sqlite else sql, (product_image(p[0], p[1]), p[1]))
            if mrp_val is None:
                mrp, stock, rating, rev_cnt, best, trend = _demo_metrics(idx, p[3], p[5], p[6])
                if mrp is not None:
                    sql = """UPDATE products SET mrp=%s, stock=%s, rating=%s, review_count=%s,
                             is_bestseller=%s, is_trending=%s WHERE name=%s"""
                    cur.execute(
                        _translate_sql(sql) if is_sqlite else sql,
                        (mrp, stock, rating, rev_cnt, best, trend, p[1]),
                    )

    conn.commit()
    cur.close()
    conn.close()


if __name__ == "__main__":
    init_db()
    print("Database ready:", DB_NAME)

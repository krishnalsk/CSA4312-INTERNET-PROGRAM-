# Intelligent Office Equipment Selection System
Hybrid Multi-Criteria Product Recommendation System (Flask + MySQL + AHP + TOPSIS + Cosine Similarity)

## 1. Requirements
- Python 3.10 or newer
- MySQL 8 (or MariaDB) running on your computer

## 2. Setup
```bash
cd IntelligentOfficeEquipment
python -m venv venv
venv\Scripts\activate          # Windows      (Mac/Linux: source venv/bin/activate)
pip install -r requirements.txt
```

## 3. Configure MySQL
Open `database.py` and set `user` / `password` in `DB_CONFIG` (default: user `root`, empty password),
or set environment variables `DB_HOST`, `DB_USER`, `DB_PASSWORD`, `DB_NAME`.

## 4. Run
```bash
python app.py
```
On start-up the app creates the database `office_equipment_db`, all 7 tables, 8 categories,
36 sample products and the admin account. Then open http://127.0.0.1:5000

| Role  | Login |
|-------|-------|
| Admin | http://127.0.0.1:5000/admin/login  ->  `admin` / `admin123` |
| User  | Register a new account on the Register page |

## 5. How the recommendation works (`recommendation.py`)
1. **Filter**: only products of the chosen category with `price <= budget / quantity`.
2. **AHP**: the user rates 5 criteria (price, performance, reliability, energy efficiency, warranty) from 1 to 9.
   The rating differences fill a Saaty pairwise matrix; its principal eigenvector gives the weights
   and the consistency ratio (CR) is shown on the results page.
3. **TOPSIS**: vector-normalise, apply AHP weights, find the ideal best and worst product
   (price is a cost criterion), score = distance to worst / (distance to best + distance to worst).
4. **Cosine similarity**: TF-IDF vectors of the user's required specs + brand against each product's name, brand and specs.
5. **Hybrid score = 0.7 x TOPSIS + 0.3 x Cosine**. If the user enters no brand or specs, the ranking uses TOPSIS only.
6. Scores, rank, matched specs and the reason text are saved in the `recommendations` table.

Everything is calculated from MySQL data. There is no random number or hardcoded result.

## 6. Pages
Home, Register, Login, User Dashboard, Equipment Categories, Product Catalog (search, category, brand,
price filters, sorting), Product Details, Product Consultation Form, Recommendation Results,
Product Comparison (2-3 products, save, PDF report), Admin Dashboard, Manage Products (add / edit / delete).

## 7. Database tables
users, admins, categories, products, requirements, recommendations, comparisons (primary keys and foreign keys).

## 8. Files
```
app.py              routes, login, admin, PDF report
database.py         MySQL connection, table creation, sample data
recommendation.py   AHP, TOPSIS, cosine similarity, hybrid score
templates/          HTML pages (Jinja2 + Bootstrap 5)
static/             css, js, images
```
Bootstrap 5 is loaded from a CDN, so an internet connection is needed to see the styling.

## 9. Troubleshooting
- `Can't connect to MySQL server`: start MySQL and check the password in `database.py`.
- `Access denied`: wrong MySQL user or password.
- To reset all data: `DROP DATABASE office_equipment_db;` in MySQL and run `python app.py` again.

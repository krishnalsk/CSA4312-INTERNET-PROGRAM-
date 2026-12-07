"""Hybrid multi-criteria recommendation engine.

Steps
1. AHP     : turns the user's 1-9 importance ratings into criteria weights.
2. TOPSIS  : ranks products by closeness to the ideal product (uses the AHP weights).
3. Cosine  : compares the user's required specifications / brand with each product's
             specification text (TF-IDF + cosine similarity).
4. Hybrid  : 0.7 x TOPSIS + 0.3 x Cosine.

Everything is calculated from the product data stored in MySQL. Nothing is random.
"""
import re
import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

# column name in the products table, label shown to the user, is it a benefit criterion?
CRITERIA = [
    ("price", "Low price", False),            # cost criterion: lower is better
    ("performance", "Performance", True),
    ("reliability", "Reliability", True),
    ("energy_efficiency", "Energy efficiency", True),
    ("warranty_months", "Warranty", True),
]
COLUMNS = [c[0] for c in CRITERIA]
LABELS = [c[1] for c in CRITERIA]
IS_BENEFIT = np.array([c[2] for c in CRITERIA])

TOPSIS_WEIGHT = 0.7
COSINE_WEIGHT = 0.3
DEFAULT_RATINGS = [5, 7, 6, 4, 5]     # used for the quick comparison score
RANDOM_INDEX = {1: 0, 2: 0, 3: 0.58, 4: 0.90, 5: 1.12}   # Saaty's random index
STOP_WORDS = {"and", "with", "the", "for", "a", "an", "of", "or", "to", "in", "need", "required"}


# ---------------------------------------------------------------- AHP
def ahp_weights(ratings):
    """ratings: importance of each criterion on a 1-9 scale.
    Builds the AHP pairwise matrix (Saaty scale from the difference of ratings),
    returns (weights, consistency_ratio)."""
    n = len(ratings)
    matrix = np.ones((n, n))
    for i in range(n):
        for j in range(n):
            d = ratings[i] - ratings[j]
            matrix[i, j] = 1 + d if d >= 0 else 1 / (1 - d)
    values, vectors = np.linalg.eig(matrix)
    k = int(np.argmax(values.real))
    weights = np.abs(vectors[:, k].real)
    weights = weights / weights.sum()
    ci = (values[k].real - n) / (n - 1)
    cr = ci / RANDOM_INDEX[n]
    return weights, float(max(cr, 0))


# ---------------------------------------------------------------- TOPSIS
def topsis_scores(df, weights):
    """Return the TOPSIS closeness score (0-1) for every row of df."""
    X = df[COLUMNS].astype(float).values
    norm = np.sqrt((X ** 2).sum(axis=0))
    norm[norm == 0] = 1
    V = (X / norm) * weights
    best = np.where(IS_BENEFIT, V.max(axis=0), V.min(axis=0))
    worst = np.where(IS_BENEFIT, V.min(axis=0), V.max(axis=0))
    d_best = np.sqrt(((V - best) ** 2).sum(axis=1))
    d_worst = np.sqrt(((V - worst) ** 2).sum(axis=1))
    total = d_best + d_worst
    return np.where(total == 0, 1.0, d_worst / np.where(total == 0, 1, total))


# ---------------------------------------------------------------- Cosine similarity
def clean_text(text):
    text = (text or "").lower()
    text = re.sub(r"(\d+)\s*(gb|tb|hz|dpi|ppm|ipm|inch|lumens|port|month)", r"\1\2", text)
    return re.sub(r"[^a-z0-9. ]+", " ", text)


def product_text(row):
    return clean_text(f"{row['name']} {row['brand']} {row['specs']}")


def requirement_tokens(required_specs):
    tokens = [t for t in clean_text(required_specs).split() if len(t) > 1 and t not in STOP_WORDS]
    return list(dict.fromkeys(tokens))


def cosine_scores(df, required_specs, brand):
    """Cosine similarity between the user's wishes and each product description."""
    query = clean_text(f"{required_specs} {brand}").strip()
    docs = [product_text(r) for _, r in df.iterrows()]
    vectorizer = TfidfVectorizer(token_pattern=r"[a-z0-9.]+")
    matrix = vectorizer.fit_transform(docs + [query])
    return cosine_similarity(matrix[-1], matrix[:-1]).ravel()


def matched_specs(row, required_specs):
    words = set(product_text(row).split())
    return [t for t in requirement_tokens(required_specs) if t in words]


# ---------------------------------------------------------------- reasons
def build_reason(row, df, weights, budget, quantity, brand, matches, has_prefs):
    parts = []
    # strongest criteria: weighted and scaled against the other candidates
    scaled = []
    for idx, (col, label, benefit) in enumerate(CRITERIA):
        lo, hi = df[col].astype(float).min(), df[col].astype(float).max()
        s = 1.0 if hi == lo else (float(row[col]) - lo) / (hi - lo)
        s = s if benefit else 1 - s
        scaled.append((weights[idx] * s, label, s))
    scaled.sort(reverse=True)
    strong = [lbl.lower() for _, lbl, s in scaled if s >= 0.6][:2]
    if strong:
        parts.append("Strong on " + " and ".join(strong) + " for your priorities.")
    per_unit = budget / quantity
    saving = per_unit - float(row["price"])
    parts.append(f"Costs Rs. {float(row['price']):,.0f} per unit (Rs. {saving:,.0f} under your per-unit budget); "
                 f"Rs. {float(row['price']) * quantity:,.0f} for {quantity} unit(s).")
    if brand and brand.lower() in row["brand"].lower():
        parts.append(f"Matches your preferred brand ({row['brand']}).")
    if matches:
        parts.append("Matches your specifications: " + ", ".join(matches) + ".")
    elif has_prefs:
        parts.append("Does not match the specification keywords you entered.")
    return " ".join(parts)


# ---------------------------------------------------------------- main entry
def recommend(products, budget, quantity, brand, required_specs, ratings, top_n=10):
    """products: list of dicts from MySQL. Returns a ranked list of dicts."""
    df = pd.DataFrame(products)
    if df.empty:
        return []
    df["price"] = df["price"].astype(float)
    df = df[df["price"] <= budget / quantity].reset_index(drop=True)   # budget filter
    if df.empty:
        return []

    weights, _ = ahp_weights(ratings)
    topsis = topsis_scores(df, weights)

    has_prefs = bool((brand or "").strip() or (required_specs or "").strip())
    if has_prefs:
        cosine = cosine_scores(df, required_specs or "", brand or "")
        hybrid = TOPSIS_WEIGHT * topsis + COSINE_WEIGHT * cosine
    else:                                   # nothing to match: rank on TOPSIS only
        cosine = np.zeros(len(df))
        hybrid = topsis

    df["topsis"], df["cosine"], df["hybrid"] = topsis, cosine, hybrid
    df = df.sort_values("hybrid", ascending=False).reset_index(drop=True)

    results = []
    for rank, (_, row) in enumerate(df.head(top_n).iterrows(), start=1):
        spec_matches = matched_specs(row, required_specs)
        brand_ok = bool(brand and brand.lower() in row["brand"].lower())
        shown = ([f"brand {row['brand']}"] if brand_ok else []) + spec_matches
        results.append({
            "product_id": int(row["id"]),
            "rank": rank,
            "topsis": float(row["topsis"]),
            "cosine": float(row["cosine"]),
            "hybrid": float(row["hybrid"]),
            "matched": ", ".join(shown),
            "reason": build_reason(row, df, weights, budget, quantity, brand or "",
                                   spec_matches, has_prefs),
        })
    return results


def quick_scores(products):
    """TOPSIS score of a few chosen products with balanced default weights
    (used on the comparison page when no consultation scores exist)."""
    df = pd.DataFrame(products)
    weights, _ = ahp_weights(DEFAULT_RATINGS)
    df["price"] = df["price"].astype(float)
    scores = topsis_scores(df, weights)
    return {int(pid): float(s) for pid, s in zip(df["id"], scores)}


def explain_product(product, category_products):
    """Compute balanced TOPSIS score and top criteria strengths for a product among category peers."""
    if not category_products:
        return {"score": 0.0, "strengths": []}
    df = pd.DataFrame(category_products)
    df["price"] = df["price"].astype(float)
    weights, _ = ahp_weights(DEFAULT_RATINGS)
    scores = topsis_scores(df, weights)
    score_map = {int(pid): float(s) for pid, s in zip(df["id"], scores)}

    strengths = []
    for idx, (col, label, benefit) in enumerate(CRITERIA):
        lo, hi = df[col].astype(float).min(), df[col].astype(float).max()
        s = 1.0 if hi == lo else (float(product[col]) - lo) / (hi - lo)
        s = s if benefit else 1.0 - s
        if s >= 0.55:
            strengths.append((weights[idx] * s, label, round(s * 100)))
    strengths.sort(reverse=True)
    return {
        "score": score_map.get(int(product["id"]), 0.0),
        "strengths": [{"label": lbl, "pct": pct} for _, lbl, pct in strengths[:3]],
    }

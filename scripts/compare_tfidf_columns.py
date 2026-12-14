import ast
import os
import time
import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer


def parse_list_col(val):
    """Mengurai kolom list string, pipe-separated, atau comma-separated menjadi list."""
    if pd.isna(val) or str(val).strip() == "":
        return []
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    text = str(val).strip()
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = ast.literal_eval(text)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except (ValueError, SyntaxError):
            pass
    sep = "|" if "|" in text else ","
    return [x.strip() for x in text.split(sep) if x.strip()]


def clean_tokens(items):
    """Menghapus spasi internal tiap entitas (mis. 'Science Fiction' -> 'ScienceFiction')."""
    return " ".join(item.replace(" ", "") for item in items if item)


def jaccard_similarity(set_a, set_b):
    if not set_a or not set_b:
        return 0.0
    union = set_a | set_b
    return len(set_a & set_b) / len(union) if union else 0.0


def compute_weighted_rating(df):
    """Menghitung Bayesian Weighted Rating skala [0, 1] sesuai Persamaan (6)."""
    valid_ratings = df.loc[df["vote_count"] > 0, "vote_average"]
    C = valid_ratings.mean()
    m = df["vote_count"].quantile(0.80)
    v = df["vote_count"].values
    R = df["vote_average"].values
    wr = (v / (v + m)) * R + (m / (v + m)) * C
    return wr / 10.0


def rerank_candidates(sim_scores, wr_scores, query_idx, pool_size=200, alpha=0.2, top_k=10):
    """Menyaring 200 kandidat teratas dan melakukan re-ranking sesuai Persamaan (7)."""
    scores = sim_scores.copy()
    scores[query_idx] = -1.0

    positive_idx = np.where(scores > 0)[0]
    if len(positive_idx) == 0:
        fallback = np.argsort(wr_scores)[::-1][:top_k]
        return fallback, wr_scores[fallback]

    if len(positive_idx) > pool_size:
        top_pool = positive_idx[np.argpartition(scores[positive_idx], -pool_size)[-pool_size:]]
    else:
        top_pool = positive_idx

    s_pool = scores[top_pool]
    r_pool = wr_scores[top_pool]

    s_min, s_max = s_pool.min(), s_pool.max()
    r_min, r_max = r_pool.min(), r_pool.max()

    s_norm = (s_pool - s_min) / (s_max - s_min) if s_max > s_min else np.ones_like(s_pool)
    r_norm = (r_pool - r_min) / (r_max - r_min) if r_max > r_min else np.ones_like(r_pool)

    final_score = (1.0 - alpha) * s_norm + alpha * r_norm
    ranked_local = np.argsort(final_score)[::-1][:top_k]
    return top_pool[ranked_local], final_score[ranked_local]


def main():
    csv_candidates = ["data/processed/movies_clean_final.csv", "movies_clean_final.csv"]
    csv_path = next((p for p in csv_candidates if os.path.exists(p)), None)
    if csv_path is None:
        raise FileNotFoundError("Berkas movies_clean_final.csv tidak ditemukan di data/ maupun root.")

    df = pd.read_csv(csv_path)
    df["overview_clean"] = df["overview"].fillna("").astype(str).str.strip()
    df["genres_parsed"] = df["genres_list"].apply(parse_list_col)
    df["keywords_parsed"] = df["keywords_list"].apply(parse_list_col)
    df["director_parsed"] = df["director"].apply(parse_list_col)

    df["genres_str"] = df["genres_parsed"].apply(clean_tokens)
    df["keywords_str"] = df["keywords_parsed"].apply(clean_tokens)
    df["director_str"] = df["director_parsed"].apply(clean_tokens)

    # 1. TF-IDF Gabungan (Baseline Sistem Saat Ini)
    df["tag_combined"] = (
        df["overview_clean"] + " " +
        df["genres_str"] + " " +
        df["keywords_str"] + " " +
        df["director_str"]
    ).str.strip()

    t0 = time.perf_counter()
    vec_combined = TfidfVectorizer(
        stop_words="english", min_df=2, max_df=0.8, ngram_range=(1, 1), sublinear_tf=True
    )
    mat_combined = vec_combined.fit_transform(df["tag_combined"])
    fit_time_combined = time.perf_counter() - t0
    vocab_combined = mat_combined.shape[1]

    # 2. TF-IDF Terpisah per Kolom (4 Vectorizer Independen dengan Normalisasi L2 Masing-masing)
    # Catatan: min_df=1 pada genres & director agar sutradara berfilm tunggal tidak tereliminasi
    t0 = time.perf_counter()
    vec_overview = TfidfVectorizer(stop_words="english", min_df=2, max_df=0.8, sublinear_tf=True)
    vec_keywords = TfidfVectorizer(stop_words="english", min_df=2, max_df=0.8, sublinear_tf=True)
    vec_genres = TfidfVectorizer(min_df=1, max_df=0.95, sublinear_tf=True)
    vec_director = TfidfVectorizer(min_df=1, max_df=0.95, sublinear_tf=True)

    mat_overview = vec_overview.fit_transform(df["overview_clean"])
    mat_keywords = vec_keywords.fit_transform(df["keywords_str"])
    mat_genres = vec_genres.fit_transform(df["genres_str"])
    mat_director = vec_director.fit_transform(df["director_str"])
    fit_time_separate = time.perf_counter() - t0
    vocab_separate = (
        mat_overview.shape[1] + mat_keywords.shape[1] + mat_genres.shape[1] + mat_director.shape[1]
    )

    wr_scores = compute_weighted_rating(df)
    genre_sets = [set(g) for g in df["genres_parsed"]]

    # 300 kueri uji acak yang memiliki genre (seed tetap agar adil antar skenario)
    rng = np.random.default_rng(42)
    valid_indices = [i for i, g in enumerate(genre_sets) if len(g) > 0]
    query_indices = rng.choice(valid_indices, size=300, replace=False)

    relevant_sets = {}
    for q_idx in query_indices:
        q_genres = genre_sets[q_idx]
        relevant_sets[q_idx] = {
            j for j, g_set in enumerate(genre_sets)
            if j != q_idx and jaccard_similarity(q_genres, g_set) >= 0.5
        }

    # Format bobot: (overview, genres, keywords, director)
    scenarios = {
        "TF-IDF Gabungan (Baseline)": None,
        "TF-IDF Per Kolom - Seragam (0.25/0.25/0.25/0.25)": (0.25, 0.25, 0.25, 0.25),
        "TF-IDF Per Kolom - Alur & Keyword (0.40/0.20/0.25/0.15)": (0.40, 0.20, 0.25, 0.15),
        "TF-IDF Per Kolom - Genre & Tema (0.30/0.30/0.25/0.15)": (0.30, 0.30, 0.25, 0.15),
    }

    results = []
    for name, weights in scenarios.items():
        p5_list, r5_list, p10_list, r10_list, lat_list = [], [], [], [], []

        for q_idx in query_indices:
            rel_set = relevant_sets[q_idx]
            if not rel_set:
                continue

            q_start = time.perf_counter()
            if weights is None:
                sim = (mat_combined @ mat_combined[q_idx].T).toarray().ravel()
            else:
                w_ov, w_ge, w_kw, w_di = weights
                s_ov = (mat_overview @ mat_overview[q_idx].T).toarray().ravel()
                s_ge = (mat_genres @ mat_genres[q_idx].T).toarray().ravel()
                s_kw = (mat_keywords @ mat_keywords[q_idx].T).toarray().ravel()
                s_di = (mat_director @ mat_director[q_idx].T).toarray().ravel()
                sim = w_ov * s_ov + w_ge * s_ge + w_kw * s_kw + w_di * s_di

            top10_idx, _ = rerank_candidates(sim, wr_scores, q_idx, pool_size=200, alpha=0.2, top_k=10)
            lat_list.append((time.perf_counter() - q_start) * 1000.0)

            top5_idx = top10_idx[:5]
            hits5 = sum(1 for idx in top5_idx if idx in rel_set)
            hits10 = sum(1 for idx in top10_idx if idx in rel_set)

            p5_list.append(hits5 / 5.0)
            r5_list.append(hits5 / len(rel_set))
            p10_list.append(hits10 / 10.0)
            r10_list.append(hits10 / len(rel_set))

        results.append({
            "Metode": name,
            "Total_Fitur": vocab_combined if weights is None else vocab_separate,
            "Precision@5": round(float(np.mean(p5_list)), 4),
            "Recall@5": round(float(np.mean(r5_list)), 4),
            "Precision@10": round(float(np.mean(p10_list)), 4),
            "Recall@10": round(float(np.mean(r10_list)), 4),
            "Latensi_ms": round(float(np.mean(lat_list)), 2),
        })

    os.makedirs("reports", exist_ok=True)
    res_df = pd.DataFrame(results)
    res_df.to_csv("reports/tfidf_column_comparison.csv", index=False)

    print("\n=== PERBANDINGAN METRIK KUANTITATIF (300 KUERI) ===")
    print(res_df.to_string(index=False))
    print(
        f"\nWaktu Fit -> Gabungan: {fit_time_combined:.2f}s ({vocab_combined} fitur) | "
        f"Per Kolom: {fit_time_separate:.2f}s ({vocab_separate} fitur: "
        f"ov={mat_overview.shape[1]}, ge={mat_genres.shape[1]}, "
        f"kw={mat_keywords.shape[1]}, di={mat_director.shape[1]})"
    )

    # Perbandingan Kualitatif Top-5 untuk melihat "perbedaan rasa" rekomendasi
    sample_titles = ["inception", "the dark knight"]
    qual_lines = []

    for target in sample_titles:
        matches = df.index[df["title"].str.lower() == target].tolist()
        if not matches:
            continue
        q_idx = matches[0]
        qual_lines.append("=" * 80)
        qual_lines.append(
            f"FILM ACUAN: {df.loc[q_idx, 'title']} ({df.loc[q_idx, 'release_year']}) | "
            f"Genre: {df.loc[q_idx, 'genres_parsed']} | Sutradara: {df.loc[q_idx, 'director_parsed']}"
        )
        qual_lines.append("=" * 80)

        s_ov_all = (mat_overview @ mat_overview[q_idx].T).toarray().ravel()
        s_ge_all = (mat_genres @ mat_genres[q_idx].T).toarray().ravel()
        s_kw_all = (mat_keywords @ mat_keywords[q_idx].T).toarray().ravel()
        s_di_all = (mat_director @ mat_director[q_idx].T).toarray().ravel()

        for name, weights in scenarios.items():
            if weights is None:
                sim = (mat_combined @ mat_combined[q_idx].T).toarray().ravel()
            else:
                w_ov, w_ge, w_kw, w_di = weights
                sim = w_ov * s_ov_all + w_ge * s_ge_all + w_kw * s_kw_all + w_di * s_di_all

            top5_idx, top5_final = rerank_candidates(sim, wr_scores, q_idx, pool_size=200, alpha=0.2, top_k=5)
            qual_lines.append(f"\n[{name}]")
            for rank, (idx, f_score) in enumerate(zip(top5_idx, top5_final), start=1):
                row = df.loc[idx]
                detail_col = (
                    f" (ov={s_ov_all[idx]:.3f}, ge={s_ge_all[idx]:.3f}, "
                    f"kw={s_kw_all[idx]:.3f}, di={s_di_all[idx]:.3f})"
                    if weights is not None else ""
                )
                qual_lines.append(
                    f"  {rank}. {row['title']} ({row['release_year']}) | "
                    f"Sim={sim[idx]:.4f}{detail_col} | Akhir={f_score:.4f} | "
                    f"Genre={row['genres_parsed']} | Sutradara={row['director_parsed']}"
                )
        qual_lines.append("")

    qual_report = "\n".join(qual_lines)
    with open("reports/tfidf_column_qualitative.txt", "w", encoding="utf-8") as f:
        f.write(qual_report)
    print("\n" + qual_report)


if __name__ == "__main__":
    main()
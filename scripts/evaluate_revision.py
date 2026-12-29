import ast
import os
import pickle
import time
import numpy as np
import pandas as pd
from scipy import sparse
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize

# Ubah menjadi True setelah file vektor dari Widhi diletakkan di data/processed/sbert_embeddings.npy
USE_SBERT = True
SBERT_PATH = "data/processed/sbert_embeddings_all_minilm_l6_v2.npy"
SBERT_IDS_PATH = "data/processed/sbert_movie_ids.csv"

def parse_list_col(val):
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
    return " ".join(item.replace(" ", "") for item in items if item)


def compute_weighted_rating(df):
    """Bayesian Weighted Rating skala [0, 1] sesuai Persamaan (6)."""
    valid_ratings = df.loc[df["vote_count"] > 0, "vote_average"]
    C = valid_ratings.mean()
    m = df["vote_count"].quantile(0.80)
    v = df["vote_count"].values
    R = df["vote_average"].values
    wr = (v / (v + m)) * R + (m / (v + m)) * C
    return (wr / 10.0).astype(np.float32)


def rerank_candidates(sim_scores, wr_scores, exclude_indices, pool_size=200, alpha=0.2, top_k=10):
    """Penyaringan 200 kandidat teratas dan re-ranking hibrida sesuai Persamaan (7)."""
    scores = sim_scores.copy()
    if exclude_indices:
        scores[list(exclude_indices)] = -1.0

    positive_idx = np.where(scores > 0)[0]
    if len(positive_idx) == 0:
        fallback = [i for i in np.argsort(wr_scores)[::-1] if i not in exclude_indices][:top_k]
        return np.array(fallback, dtype=int)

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
    return top_pool[ranked_local]


def evaluate_predictions(predictions_list, ground_truths_list, mat_content, id_to_idx, k=10):
    """Menghitung Precision@K, Recall@K, NDCG@K, Catalog Coverage, dan Intra-List Diversity."""
    precisions, recalls, ndcgs, diversities = [], [], [], []
    recommended_all = set()
    n_catalog = len(id_to_idx)

    for preds, gt in zip(predictions_list, ground_truths_list):
        top_preds = preds[:k]
        recommended_all.update(top_preds)

        hits = [1 if item in gt else 0 for item in top_preds]
        num_hits = sum(hits)

        precisions.append(num_hits / k)
        recalls.append(num_hits / len(gt))

        dcg = sum(rel / np.log2(i + 2) for i, rel in enumerate(hits))
        ideal_len = min(k, len(gt))
        idcg = sum(1.0 / np.log2(i + 2) for i in range(ideal_len))
        ndcgs.append(dcg / idcg if idcg > 0 else 0.0)

        rec_indices = [id_to_idx[fid] for fid in top_preds if fid in id_to_idx]
        if len(rec_indices) >= 2:
            sub_vecs = mat_content[rec_indices]
            sim_mat = (sub_vecs @ sub_vecs.T).toarray()
            triu_vals = sim_mat[np.triu_indices(len(rec_indices), k=1)]
            diversities.append(float(np.mean(1.0 - triu_vals)))
        else:
            diversities.append(0.0)

    coverage_pct = (len(recommended_all) / n_catalog) * 100.0

    return {
        f"Precision@{k}": round(float(np.mean(precisions)), 4),
        f"Recall@{k}": round(float(np.mean(recalls)), 4),
        f"NDCG@{k}": round(float(np.mean(ndcgs)), 4),
        f"Coverage@{k}_%": round(coverage_pct, 2),
        f"Diversity@{k}": round(float(np.mean(diversities)), 4),
    }


def main():
    print("[1/4] Memuat katalog dan ground truth...", flush=True)
    csv_candidates = ["data/processed/movies_clean_final.csv", "movies_clean_final.csv"]
    csv_path = next((p for p in csv_candidates if os.path.exists(p)), None)
    if csv_path is None:
        raise FileNotFoundError("Berkas movies_clean_final.csv tidak ditemukan.")

    gt_path = "data/processed/ground_truth_moviematch.pkl"
    if not os.path.exists(gt_path):
        raise FileNotFoundError(
            "Berkas ground_truth_moviematch.pkl belum ada. Jalankan prepare_ground_truth.py dulu."
        )

    df = pd.read_csv(csv_path).reset_index(drop=True)
    df["id"] = df["id"].astype(int)
    n_catalog = len(df)
    id_to_idx = {int(mid): idx for idx, mid in enumerate(df["id"])}
    idx_to_id = df["id"].to_numpy()

    with open(gt_path, "rb") as f:
        gt_bundle = pickle.load(f)

    loo_queries = gt_bundle["loo_queries"]
    coliked_queries = gt_bundle["coliked_queries"]

    print("[2/4] Membangun matriks vektor TF-IDF...", flush=True)
    df["overview_clean"] = df["overview"].fillna("").astype(str).str.strip()
    df["genres_str"] = df["genres_list"].apply(parse_list_col).apply(clean_tokens)
    df["keywords_str"] = df["keywords_list"].apply(parse_list_col).apply(clean_tokens)
    df["director_str"] = df["director"].apply(parse_list_col).apply(clean_tokens)

    df["tag_combined"] = (
        df["overview_clean"] + " " +
        df["genres_str"] + " " +
        df["keywords_str"] + " " +
        df["director_str"]
    ).str.strip()

    vec_combined = TfidfVectorizer(
        stop_words="english", min_df=2, max_df=0.8, ngram_range=(1, 1),
        sublinear_tf=True, dtype=np.float32
    )
    mat_combined = vec_combined.fit_transform(df["tag_combined"]).tocsr()

    vec_overview = TfidfVectorizer(stop_words="english", min_df=2, max_df=0.8, sublinear_tf=True, dtype=np.float32)
    vec_keywords = TfidfVectorizer(stop_words="english", min_df=2, max_df=0.8, sublinear_tf=True, dtype=np.float32)
    vec_genres = TfidfVectorizer(min_df=1, max_df=0.95, sublinear_tf=True, dtype=np.float32)
    vec_director = TfidfVectorizer(min_df=1, max_df=0.95, sublinear_tf=True, dtype=np.float32)

    mat_overview = vec_overview.fit_transform(df["overview_clean"])
    mat_keywords = vec_keywords.fit_transform(df["keywords_str"])
    mat_genres = vec_genres.fit_transform(df["genres_str"])
    mat_director = vec_director.fit_transform(df["director_str"])

    # Gabungkan tiap skenario Per Kolom menjadi satu matriks CSR berbobot akar kuadrat
    # Secara matematis 100% identik dengan penjumlahan berbobot, namun jauh lebih cepat
    def build_weighted_matrix(w_ov, w_ge, w_kw, w_di):
        return sparse.hstack([
            np.sqrt(w_ov) * mat_overview,
            np.sqrt(w_ge) * mat_genres,
            np.sqrt(w_kw) * mat_keywords,
            np.sqrt(w_di) * mat_director,
        ]).tocsr().astype(np.float32)

    model_matrices = {
        "TF-IDF Gabungan": mat_combined,
        "Per Kolom - Seragam": build_weighted_matrix(0.25, 0.25, 0.25, 0.25),
        "Per Kolom - Alur & Keyword": build_weighted_matrix(0.40, 0.20, 0.25, 0.15),
        "Per Kolom - Genre & Tema": build_weighted_matrix(0.30, 0.30, 0.25, 0.15),
    }

    if USE_SBERT:
        if not os.path.exists(SBERT_PATH) or not os.path.exists(SBERT_IDS_PATH):
            raise FileNotFoundError(
                f"Pastikan {SBERT_PATH} dan {SBERT_IDS_PATH} sudah ada di data/processed/."
            )
        raw_sbert = np.load(SBERT_PATH, mmap_mode="r")
        sbert_ids = pd.read_csv(SBERT_IDS_PATH)["id"].astype(int).to_numpy()

        if len(sbert_ids) != raw_sbert.shape[0]:
            raise ValueError("Jumlah baris sbert_movie_ids.csv tidak sama dengan file .npy.")

        # Selaraskan urutan baris matriks SBERT agar 100% cocok dengan df["id"]
        sbert_id_to_row = {int(mid): i for i, mid in enumerate(sbert_ids)}
        missing_ids = [mid for mid in df["id"] if mid not in sbert_id_to_row]
        if missing_ids:
            raise ValueError(f"Ada {len(missing_ids)} ID katalog yang tidak ditemukan di SBERT.")

        aligned_rows = [sbert_id_to_row[int(mid)] for mid in df["id"]]
        mat_sbert = normalize(np.asarray(raw_sbert[aligned_rows], dtype=np.float32), norm="l2")
        model_matrices["SBERT Baseline"] = mat_sbert

    wr_scores = compute_weighted_rating(df)
    popular_order_ids = idx_to_id[np.argsort(wr_scores)[::-1]]

    models = ["Random Baseline", "Popular Baseline"] + list(model_matrices.keys())
    rng_eval = np.random.default_rng(seed=123)

    def run_scenario(step_label, scenario_name, queries, is_personal):
        print(f"\n{step_label} Menjalankan skenario {scenario_name} ({len(queries)} kueri)...", flush=True)
        rows = []
        gt_list = [q["ground_truth"] for q in queries]

        for model_name in models:
            t_model = time.perf_counter()
            preds_top10, latencies = [], []
            mat = model_matrices.get(model_name)

            for q in queries:
                t0 = time.perf_counter()
                if is_personal:
                    hist_ids = q["history"]
                    exclude_idx = {id_to_idx[mid] for mid in hist_ids if mid in id_to_idx}
                    if model_name == "Random Baseline":
                        picks = rng_eval.choice(n_catalog, size=25, replace=False)
                        recs = [int(idx_to_id[i]) for i in picks if i not in exclude_idx][:10]
                    elif model_name == "Popular Baseline":
                        hist_set = set(hist_ids)
                        recs = [int(mid) for mid in popular_order_ids if mid not in hist_set][:10]
                    else:
                        hist_idx = [id_to_idx[mid] for mid in hist_ids]
                        if USE_SBERT and model_name == "SBERT Baseline":
                            sim_block = mat @ mat[hist_idx].T
                        else:
                            sim_block = (mat @ mat[hist_idx].T).toarray()
                        s_gabung = np.max(sim_block, axis=1)
                        top_idx = rerank_candidates(s_gabung, wr_scores, exclude_idx, top_k=10)
                        recs = idx_to_id[top_idx].tolist()
                else:
                    anchor_id = q["anchor_id"]
                    anchor_idx = id_to_idx[anchor_id]
                    if model_name == "Random Baseline":
                        picks = rng_eval.choice(n_catalog, size=15, replace=False)
                        recs = [int(idx_to_id[i]) for i in picks if i != anchor_idx][:10]
                    elif model_name == "Popular Baseline":
                        recs = [int(mid) for mid in popular_order_ids if mid != anchor_id][:10]
                    else:
                        if USE_SBERT and model_name == "SBERT Baseline":
                            s_vec = mat @ mat[anchor_idx]
                        else:
                            s_vec = (mat @ mat[anchor_idx].T).toarray().ravel()
                        top_idx = rerank_candidates(s_vec, wr_scores, {anchor_idx}, top_k=10)
                        recs = idx_to_id[top_idx].tolist()

                latencies.append((time.perf_counter() - t0) * 1000.0)
                preds_top10.append(recs)

            m5 = evaluate_predictions(preds_top10, gt_list, mat_combined, id_to_idx, k=5)
            m10 = evaluate_predictions(preds_top10, gt_list, mat_combined, id_to_idx, k=10)

            row = {"Skenario": scenario_name, "Model": model_name}
            row.update(m5)
            row.update(m10)
            row["Latensi_ms"] = round(float(np.mean(latencies)), 2)
            rows.append(row)

            elapsed = time.perf_counter() - t_model
            print(f"  - {model_name:<28} selesai ({elapsed:.1f} detik)", flush=True)

        return pd.DataFrame(rows)

    df_coliked = run_scenario("[3/4]", "Co-Liked Items (Film Serupa)", coliked_queries, is_personal=False)
    df_loo = run_scenario("[4/4]", "Leave-One-Out (Rekomendasi Personal)", loo_queries, is_personal=True)

    final_df = pd.concat([df_coliked, df_loo], ignore_index=True)
    os.makedirs("reports", exist_ok=True)
    out_csv = "reports/revision_evaluation_results.csv"
    out_txt = "reports/revision_evaluation_summary.txt"

    final_df.to_csv(out_csv, index=False)
    table_str = final_df.to_string(index=False)
    with open(out_txt, "w", encoding="utf-8") as f:
        f.write("=== HASIL EVALUASI GROUND TRUTH INDEPENDEN (MOVIEMATCH) ===\n\n")
        f.write(table_str + "\n")

    print("\n" + table_str)
    print(f"\nHasil disimpan ke:\n- {out_csv}\n- {out_txt}")


if __name__ == "__main__":
    main()
import os
import pickle
import numpy as np
import pandas as pd


def resolve_path(candidates: list[str], label: str) -> str:
    path = next((p for p in candidates if os.path.exists(p)), None)
    if path is None:
        raise FileNotFoundError(
            f"Berkas {label} tidak ditemukan. Lokasi yang dicari: {candidates}"
        )
    return path


def main():
    movies_path = resolve_path(
        ["data/processed/movies_clean_final.csv", "movies_clean_final.csv"],
        "movies_clean_final.csv",
    )
    ratings_path = resolve_path(
        ["data/raw/ratings_small.csv", "data/ratings_small.csv", "ratings_small.csv"],
        "ratings_small.csv",
    )
    links_path = resolve_path(
        ["data/raw/links_small.csv", "data/links_small.csv", "links_small.csv"],
        "links_small.csv",
    )

    movies_df = pd.read_csv(movies_path)
    ratings_df = pd.read_csv(ratings_path)
    links_df = pd.read_csv(links_path)

    movies_df["id"] = movies_df["id"].astype(int)
    valid_tmdb_ids = set(movies_df["id"].tolist())

    # 1. Pemetaan movieId -> tmdbId dan penyaringan film yang ada di katalog
    links_clean = links_df.dropna(subset=["tmdbId"]).copy()
    links_clean["tmdbId"] = links_clean["tmdbId"].astype(int)

    merged = ratings_df.merge(
        links_clean[["movieId", "tmdbId"]], on="movieId", how="inner"
    )
    merged = merged[merged["tmdbId"].isin(valid_tmdb_ids)].copy()

    # 2. Ambil preferensi positif (rating >= 4.0) terurut kronologis
    liked_df = (
        merged[merged["rating"] >= 4.0]
        .sort_values("timestamp")
        .drop_duplicates(subset=["userId", "tmdbId"], keep="last")
    )

    # 3. Skenario A: Leave-One-Out (untuk Rekomendasi Personal / recommend_for_user)
    user_counts = liked_df.groupby("userId")["tmdbId"].count()
    eligible_users = user_counts[user_counts >= 5].index

    loo_queries = []
    for uid, group in liked_df[liked_df["userId"].isin(eligible_users)].groupby("userId"):
        seq = group["tmdbId"].tolist()
        target_film = seq[-1]          # Sembunyikan 1 film terakhir sebagai kunci jawaban
        history_films = seq[:-1][-10:] # Maksimal L=10 riwayat terbaru
        loo_queries.append({
            "user_id": int(uid),
            "history": history_films,
            "ground_truth": {int(target_film)},
        })

    # 4. Skenario B: Co-Liked Items (untuk Film Serupa Otomatis / recommend)
    film_user_map = liked_df.groupby("tmdbId")["userId"].apply(set).to_dict()
    user_film_map = liked_df.groupby("userId")["tmdbId"].apply(set).to_dict()

    anchor_candidates = sorted(
        [fid for fid, users in film_user_map.items() if len(users) >= 5]
    )
    rng = np.random.default_rng(seed=42)
    sampled_anchors = rng.choice(
        anchor_candidates, size=min(300, len(anchor_candidates)), replace=False
    ).tolist()

    coliked_queries = []
    for anchor_id in sampled_anchors:
        liking_users = film_user_map[anchor_id]
        co_counts = {}
        for uid in liking_users:
            for other_fid in user_film_map[uid]:
                if other_fid != anchor_id:
                    co_counts[other_fid] = co_counts.get(other_fid, 0) + 1

        relevant_set = {int(fid) for fid, cnt in co_counts.items() if cnt >= 2}
        if len(relevant_set) >= 3:
            coliked_queries.append({
                "anchor_id": int(anchor_id),
                "ground_truth": relevant_set,
            })

    stats = {
        "total_positive_interactions": int(len(liked_df)),
        "unique_users_positive": int(liked_df["userId"].nunique()),
        "unique_movies_positive": int(liked_df["tmdbId"].nunique()),
        "eligible_users_loo": int(len(loo_queries)),
        "anchor_films_coliked": int(len(coliked_queries)),
    }

    os.makedirs("data/processed", exist_ok=True)
    out_path = "data/processed/ground_truth_moviematch.pkl"
    with open(out_path, "wb") as f:
        pickle.dump(
            {
                "loo_queries": loo_queries,
                "coliked_queries": coliked_queries,
                "stats": stats,
            },
            f,
        )

    print("=== RINGKASAN GROUND TRUTH INDEPENDEN ===")
    for k, v in stats.items():
        print(f"  {k}: {v:,}")
    print(f"\nTersimpan di: {out_path}")


if __name__ == "__main__":
    main()
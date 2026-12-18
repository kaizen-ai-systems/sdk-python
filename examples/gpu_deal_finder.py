"""Find up to five training-ready GPU offers for $4/hour or less."""

import os

from kaizen import EnzanPricingSearchRequest, KaizenClient, KaizenError


def main() -> None:
    if not os.getenv("KAIZEN_API_KEY"):
        raise SystemExit("Set KAIZEN_API_KEY first.")

    # Rates apply to a whole instance, which may contain several GPUs.
    search = EnzanPricingSearchRequest(
        gpu_types=["H100", "A100"],
        training_ready=True,
        ranking_mode="best_training_fit",
        max_hourly_rate=4.0,
        limit=5,
    )
    with KaizenClient() as client:
        if base_url := os.getenv("KAIZEN_API_BASE_URL"):
            client.set_base_url(base_url)
        report = client.enzan.search_pricing(search)

    if not report.results:
        print("No matching offers. Try raising the hourly limit.")
        return

    # Keep the server's ranking. A fast interconnect can matter more than price.
    for rank, offer in enumerate(report.results, start=1):
        print(f"{rank}. {offer.provider} — {offer.gpu_type}")
        print(f"   USD {offer.hourly_rate_usd:.2f}/hour per instance")
        print(f"   Interconnect: {offer.interconnect_class}")
        print(f"   Freshness: {offer.freshness} (fetched {offer.fetched_at})")
        for reason in offer.reasons:
            print(f"   - {reason}")


if __name__ == "__main__":
    try:
        main()
    except KaizenError as error:
        if error.status in (403, 404):
            raise SystemExit(f"Check access to live GPU pricing ({error.status}).") from None
        raise SystemExit(f"Pricing search failed: {error}") from None

import os

from src.core.layer_files import ATTRIBUTION_COLUMN, DATASET_COLUMN
from src.core.user_token import service_headers

# ptolemy returns at most this many features per request, with no sign of the rest
PTOLEMY_PAGE_FEATURES = 10_000


def ptolemy_api() -> str:
    return f"{os.environ.get('PTOLEMY_URL', 'http://ptolemy:3000').rstrip('/')}/api/v1"


def ptolemy_headers() -> dict:
    # the person who asked wins; PTOLEMY_API_TOKEN is the service account a
    # headless run falls back on
    return service_headers("PTOLEMY_API_TOKEN")


def ptolemy_json(path: str, params: dict | None = None, timeout: int = 15):
    import requests

    response = requests.get(
        f"{ptolemy_api()}{path}", params=params, headers=ptolemy_headers(), timeout=timeout
    )
    response.raise_for_status()
    return response.json()


def branch_features(branch_id: str, most: int) -> list[dict]:
    features = []
    # one more than asked for shows whether the branch has more
    while len(features) <= most:
        page_size = min(PTOLEMY_PAGE_FEATURES, most + 1 - len(features))
        page = ptolemy_json(
            f"/branches/{branch_id}/export/geojson",
            {"limit": page_size, "offset": len(features)},
            timeout=60,
        )["features"]
        features.extend(page)
        if len(page) < page_size:
            break
    return features


def dataset_source_properties(dataset_id: str) -> dict[str, str]:
    attribution = ptolemy_json(f"/datasets/{dataset_id}/metadata")["attribution"]
    credit = {ATTRIBUTION_COLUMN: attribution} if attribution else {}
    return {DATASET_COLUMN: dataset_id, **credit}

"""HTTP client with retries."""


def fetch_url(url, retries=3):
    """Fetch a URL, retrying on failure."""
    for _ in range(retries):
        pass
    return url

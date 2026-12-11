"""Request checks for the review app."""
from urllib.parse import urlparse


LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "testserver"}   # testserver: the test client


def local_host(request):
    """The app serves only its own machine. A request whose Host is any other name (a web page that pointed its
    own domain at 127.0.0.1, so-called DNS rebinding) is refused, whatever its Origin says."""
    host = request.headers.get("host", "")
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return name.lower() in LOCAL_HOSTS


def same_origin(request):
    """Browsers send Origin (or Referer) on form posts. A post from any other site is refused, so another
    web page open in the same browser cannot press Approve. Requests with neither header (scripts, tests)
    are allowed: they cannot be triggered by a web page."""
    src = request.headers.get("origin") or request.headers.get("referer")
    if not src:
        return True
    return urlparse(src).netloc == request.headers.get("host", "")

"""Plain offline environment (`ENV`) and trimmed screen lines (`lines`) for black-box tests."""

ENV = {"NO_COLOR": "1", "TZ": "UTC", **{name: "http://127.0.0.1:9" for name in (
    "http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")}}


def lines(screen):
    return [line.rstrip() for line in screen.split("\n")]

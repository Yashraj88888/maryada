from urllib.request import ProxyHandler, build_opener


def main() -> None:
    opener = build_opener(ProxyHandler({}))
    with opener.open("http://127.0.0.1:8000/healthz", timeout=2) as response:
        if response.status != 200 or response.read(8) != b"ok\n":
            raise SystemExit(1)


if __name__ == "__main__":
    main()

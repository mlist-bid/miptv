from miptv.kit import proxy


def test_moldova_proxy_has_priority_for_its_hosts():
    proxy.set_rules("http://nl:1@10.0.0.1:1", ["tv.mail.ru", "api.okko.tv"])
    proxy.set_ua_rules([], [])
    proxy.set_md_rules("http://md:1@10.0.0.2:1", ["api.okko.tv"])
    try:
        assert proxy.proxy_for("api.okko.tv") == "http://md:1@10.0.0.2:1"
        assert proxy.proxy_for("tv.mail.ru") == "http://nl:1@10.0.0.1:1"
        assert proxy.proxy_for("example.org") == ""
    finally:
        proxy.set_md_rules("", [])
        proxy.set_rules("", [])

import unittest

from ssrf_guard import BlockedUrl, validate_url

PUBLIC = "93.184.216.34"


def resolver(mapping):
    return lambda host: mapping.get(host, [])


class SsrfGuardTest(unittest.TestCase):
    def setUp(self):
        self.resolve = resolver({
            "example.com": [PUBLIC],
            "mixed.example.com": [PUBLIC, "10.0.0.5"],   # rebinding-style
            "internal.example.com": ["192.168.1.1"],
            "metadata.example.com": ["169.254.169.254"],  # cloud metadata
        })

    def ok(self, url):
        return validate_url(url, self.resolve)

    def blocked(self, url):
        with self.assertRaises(BlockedUrl, msg=url):
            validate_url(url, self.resolve)

    def test_public_host_is_pinned(self):
        target = self.ok("https://example.com/path?q=1")
        self.assertEqual(target.ip, PUBLIC)
        self.assertEqual(target.host, "example.com")
        self.assertEqual(target.port, 443)

    def test_private_and_metadata_answers_blocked(self):
        self.blocked("http://internal.example.com/")
        self.blocked("http://metadata.example.com/latest/meta-data/")
        self.blocked("http://mixed.example.com/")  # one bad answer poisons all

    def test_ip_literals(self):
        self.assertEqual(self.ok(f"http://{PUBLIC}/").ip, PUBLIC)
        for url in ("http://127.0.0.1/", "http://[::1]/", "http://10.1.2.3/",
                    "http://[::ffff:127.0.0.1]/",  # v4-mapped loopback
                    "http://169.254.169.254/", "http://0.0.0.0/"):
            self.blocked(url)

    def test_obfuscated_numeric_hosts_rejected(self):
        for url in ("http://2130706433/",      # decimal 127.0.0.1
                    "http://0x7f000001/",      # hex
                    "http://127.1/",           # short form
                    "http://0177.0.0.1/"):     # octal
            self.blocked(url)

    def test_scheme_port_credentials(self):
        self.blocked("file:///etc/passwd")
        self.blocked("gopher://example.com/")
        self.blocked("https://example.com:22/")
        self.blocked("https://user:pass@example.com/")
        self.blocked("http://localhost/admin")
        self.blocked("http://sub.localhost/admin")

    def test_unresolvable_blocked(self):
        self.blocked("https://nope.example.com/")


if __name__ == "__main__":
    unittest.main()

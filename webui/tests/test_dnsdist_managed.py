"""dnsdist's managed configuration: rendering, blocklists, the console client."""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import threading

import pytest
from nacl.secret import SecretBox
from nacl.utils import random as nacl_random

from app import dnsdist_managed as dm
from app.cdb import cdb_hash, write_cdb
from app.dnsdist_console import ConsoleError, DnsdistConsole
from app.models import DnsdistBackend, DnsdistBlocklist, DnsdistPool, DnsdistRule


def state(**overrides) -> dm.State:
    base = {
        "recursive_networks": ["10.0.0.0/8"],
        "pools": [
            DnsdistPool(name="recursor", policy="leastOutstanding", cache_size=0, builtin=True),
            DnsdistPool(
                name="auth",
                policy="leastOutstanding",
                cache_size=1000,
                cache_max_ttl=3600,
                builtin=True,
            ),
        ],
        "blocklist_dir": "/bl",
    }
    base.update(overrides)
    return dm.State(**base)


def rule(id_, matches, action, value="", direction="query"):
    return DnsdistRule(
        id=id_,
        position=id_,
        direction=direction,
        enabled=True,
        matches_json=json.dumps(matches),
        action=action,
        action_value=value,
    )


def backend(id_, pool, address, **kw):
    values = {
        "enabled": True,
        "weight": 1,
        "order": 1,
        "transport": "plain",
        "tls_subject": "",
        "doh_path": "/dns-query",
        "tls_verify": True,
        "health_mode": "auto",
        "check_name": "",
        "check_interval": 1,
        "max_in_flight": 0,
        "use_client_subnet": False,
    }
    values.update(kw)
    return DnsdistBackend(id=id_, pool=pool, name=f"b{id_}", address=address, **values)


class TestRender:
    def test_default_routing(self):
        lua = dm.render(state())
        assert lua.index("clearRules()") < lua.index("addAction(")
        assert "pdnsRecursive:addMask(m)" in lua
        assert '"10.0.0.0/8"' in lua
        assert (
            'addAction(AndRule({RDRule(), NetmaskGroupRule(pdnsRecursive)}), PoolAction("recursor"))'
            in lua
        )
        assert 'addAction(AllRule(), PoolAction("auth"))' in lua
        assert 'getPool("auth"):setCache(newPacketCache(1000, {maxTTL=3600, minTTL=0}))' in lua
        assert 'getPool("recursor"):unsetCache()' in lua
        # Built-ins alone in their pool are not health-checked.
        assert 's:getName() == "recursor" then s:setUp()' in lua

    def test_routing_is_last_and_rules_come_first(self):
        lua = dm.render(state(rules=[rule(1, [{"type": "qname", "value": "x.test"}], "drop")]))
        assert lua.index('QNameRule("x.test.")') < lua.index('PoolAction("recursor")')

    def test_extra_backend_turns_on_health_checks(self):
        lua = dm.render(state(backends=[backend(7, "recursor", "192.0.2.53:53", weight=3)]))
        assert 's:getName() == "recursor" then s:setAuto()' in lua
        assert (
            'newServer({address="192.0.2.53:53", name="panel-7", pool="recursor", weight=3' in lua
        )

    def test_dot_and_doh_backends(self):
        lua = dm.render(
            state(
                backends=[
                    backend(
                        1, "auth", "1.1.1.1:853", transport="dot", tls_subject="one.one.one.one"
                    ),
                    backend(2, "auth", "9.9.9.9:443", transport="doh", tls_verify=False),
                ]
            )
        )
        assert 'tls="openssl", subjectName="one.one.one.one", validateCertificates=true' in lua
        assert 'validateCertificates=false, dohPath="/dns-query"' in lua

    def test_failover_chain(self):
        pools = state().pools + [
            DnsdistPool(name="upstream", policy="firstAvailable", cache_size=0)
        ]
        pools[0].failover_pool = "upstream"
        lua = dm.render(state(pools=pools))
        recursive = "AndRule({RDRule(), NetmaskGroupRule(pdnsRecursive)})"
        assert (
            f'addAction(AndRule({{{recursive}, PoolAvailableRule("recursor")}}), PoolAction("recursor"))'
            in lua
        )
        assert f'addAction({recursive}, PoolAction("upstream"))' in lua

    def test_failover_cycle_terminates(self):
        pools = state().pools
        pools[0].failover_pool = "auth"
        pools[1].failover_pool = "recursor"
        assert "PoolAction" in dm.render(state(pools=pools))

    def test_blocklists_respect_allowlists(self):
        lists = [
            DnsdistBlocklist(
                id=1, name="ads", kind="block", enabled=True, action="nxdomain", action_value=""
            ),
            DnsdistBlocklist(
                id=2, name="ok", kind="allow", enabled=True, action="nxdomain", action_value=""
            ),
        ]
        lua = dm.render(state(blocklists=lists))
        assert 'pdnsList1 = newCDBKVStore("/bl/1.cdb", 30)' in lua
        assert 'SetTagAction("pdns-allow", "1"))  -- ok' in lua
        assert 'AndRule({NotRule(TagRule("pdns-allow")), KeyValueStoreLookupRule(pdnsList1' in lua
        assert lua.index("-- ok") < lua.index("-- ads")

    def test_dynamic_blocks(self):
        st = state()
        st.settings["dynblocks"].update(
            {"query_rate": 20, "servfail_rate": 5, "exclude": ["10.0.0.0/8"], "action": "refused"}
        )
        lua = dm.render(st)
        assert (
            'pdnsDynBlocks:setQueryRate(20, 10, "Exceeded 20 queries/s", 60, DNSAction.Refused)'
            in lua
        )
        assert "setRCodeRate(DNSRCode.SERVFAIL, 5" in lua
        assert 'pdnsDynBlocks:excludeRange({"10.0.0.0/8"})' in lua
        assert "function maintenance() pdnsDynBlocks:apply() end" in lua

    def test_dynamic_blocks_off(self):
        st = state()
        st.settings["dynblocks"]["enabled"] = False
        assert "function maintenance() end" in dm.render(st)

    def test_logging(self):
        st = state()
        st.settings["logging"].update({"dnstap": "192.0.2.9:6000", "sample": 10})
        lua = dm.render(st)
        assert 'newFrameStreamTcpLogger("192.0.2.9:6000")' in lua
        assert 'addAction(ProbaRule(0.1), DnstapLogAction("powerdns", pdnsDnstap))' in lua

    def test_custom_lua_is_last(self):
        lua = dm.render(state(custom_lua="setVerbose(true)"))
        assert lua.rstrip().endswith("setVerbose(true)")

    def test_response_rules(self):
        lua = dm.render(
            state(
                rules=[
                    rule(1, [{"type": "rcode", "value": "servfail"}], "max_ttl", "30", "response")
                ]
            )
        )
        assert "addResponseAction(RCodeRule(DNSRCode.SERVFAIL), SetMaxTTLResponseAction(30))" in lua

    @pytest.mark.parametrize(
        ("matches", "action", "value"),
        [
            ([{"type": "client", "value": "not-a-net"}], "drop", ""),
            ([{"type": "qtype", "value": "A;os.exit()"}], "drop", ""),
            ([{"type": "qname", "value": 'x"); os.exit() --'}], "drop", ""),
            ([{"type": "nope", "value": ""}], "drop", ""),
            ([], "spoof", "not-an-ip"),
            ([], "pool", "bad pool!"),
            ([], "tee", "example.com:53"),
            ([], "teleport", ""),
        ],
    )
    def test_bad_input_is_rejected(self, matches, action, value):
        with pytest.raises(dm.ManagedConfigError):
            dm.render(state(rules=[rule(1, matches, action, value)]))

    def test_strings_cannot_break_out(self):
        lua = dm.render(
            state(rules=[rule(1, [{"type": "regex", "value": 'a"\n) os.exit() --'}], "drop")])
        )
        assert 'RE2Rule("a\\"\\n) os.exit() --")' in lua


class TestBlocklistParsing:
    def test_formats(self):
        assert dm.parse_list("Ads.Example.COM.\n# c\n\nbad name\n", "domains") == [
            "ads.example.com"
        ]
        assert dm.parse_list("0.0.0.0 a.test b.test\n127.0.0.1 localhost\n", "hosts") == [
            "a.test",
            "b.test",
        ]
        assert dm.parse_list("||x.test^\n||y.test^$third-party\n! c\n@@||z.test^\n", "adblock") == [
            "x.test",
            "y.test",
        ]


def read_cdb(path: str, key: bytes) -> bytes | None:
    with open(path, "rb") as handle:
        data = handle.read()
    h = cdb_hash(key)
    pos, slots = struct.unpack_from("<II", data, (h & 0xFF) * 8)
    if not slots:
        return None
    slot = (h >> 8) % slots
    for _ in range(slots):
        sh, rp = struct.unpack_from("<II", data, pos + slot * 8)
        if rp == 0:
            return None
        if sh == h:
            klen, vlen = struct.unpack_from("<II", data, rp)
            if data[rp + 8 : rp + 8 + klen] == key:
                return data[rp + 8 + klen : rp + 8 + klen + vlen]
        slot = (slot + 1) % slots
    return None


def test_cdb_round_trip(tmp_path):
    path = str(tmp_path / "x.cdb")
    names = [f"host{i}.test".encode() for i in range(2000)]
    assert write_cdb(path, ((n, b"1") for n in names)) == 2000
    assert all(read_cdb(path, n) == b"1" for n in names[::97])
    assert read_cdb(path, b"absent.test") is None


def test_compile_blocklist(tmp_path):
    item = DnsdistBlocklist(id=4, list_format="domains", entries="a.test\nb.test\n")
    assert dm.compile_blocklist(item, str(tmp_path)) == 2
    assert read_cdb(str(tmp_path / "4.cdb"), b"a.test") == b"1"


class FakeConsole:
    """The server side of dnsdist's console protocol, for one connection."""

    def __init__(self, key: bytes, replies: dict[str, str]):
        self.box = SecretBox(key)
        self.replies = replies
        self.received: list[str] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        conn, _ = self.sock.accept()
        with conn:
            theirs = conn.recv(24)
            ours = nacl_random(24)
            conn.sendall(ours)
            read_nonce = ours[:12] + theirs[12:]
            write_nonce = theirs[:12] + ours[12:]

            def inc(n):
                (c,) = struct.unpack("!I", n[:4])
                return struct.pack("!I", c + 1) + n[4:]

            while True:
                head = conn.recv(4)
                if len(head) < 4:
                    return
                (length,) = struct.unpack("!I", head)
                data = b""
                while len(data) < length:
                    data += conn.recv(length - len(data))
                command = self.box.decrypt(data, read_nonce).decode()
                read_nonce = inc(read_nonce)
                self.received.append(command)
                reply = self.box.encrypt(
                    self.replies.get(command, "").encode(), write_nonce
                ).ciphertext
                write_nonce = inc(write_nonce)
                conn.sendall(struct.pack("!I", len(reply)) + reply)


def test_console_round_trip():
    key = nacl_random(32)
    server = FakeConsole(key, {"showVersion()": "dnsdist 2.1.3\n", "return 1": "1\n"})
    with DnsdistConsole("127.0.0.1", server.port, base64.b64encode(key).decode()) as console:
        assert console.run("showVersion()") == "dnsdist 2.1.3\n"
        assert console.run("return 1") == "1\n"
    assert server.received == ["showVersion()", "return 1"]


def test_console_rejects_a_bad_key():
    with pytest.raises(ConsoleError):
        DnsdistConsole("127.0.0.1", 1, "not base64!")
    with pytest.raises(ConsoleError):
        DnsdistConsole("127.0.0.1", 1, base64.b64encode(b"short").decode())


def test_apply_without_dnsdist_saves_the_file(app, tmp_path):
    app.config.update(DNSDIST_STATE_DIR=str(tmp_path), DNSDIST_BINARY="/nonexistent")
    with app.app_context():
        dm.seed_defaults(app.config)
        result = dm.apply(app.config, push=False)
    assert result.ok
    with open(os.path.join(tmp_path, "managed.lua")) as handle:
        text = handle.read()
    assert 'PoolAction("auth")' in text
    assert "setQueryRate(50," in text


class TestListUrlGuard:
    """A blocklist URL must not reach loopback, private or metadata addresses."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/list.txt",
            "http://[::1]/list.txt",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/list.txt",
            "http://[::ffff:127.0.0.1]/list.txt",
            "ftp://example.com/list.txt",
            "https://user:pw@example.com/list.txt",
        ],
    )
    def test_rejects(self, url):
        with pytest.raises(ValueError):
            dm.check_list_url(url)

    def test_private_allowed_when_configured(self):
        assert dm.check_list_url("http://10.0.0.5/l.txt", allow_private=True)

    def test_public_address(self):
        assert dm.check_list_url("https://93.184.215.14/l.txt")

    def test_redirect_to_private_is_refused(self, monkeypatch, tmp_path):
        class Response:
            is_redirect = True
            headers = {"Location": "http://127.0.0.1/secret"}

            def close(self):
                pass

        monkeypatch.setattr(dm.requests.Session, "get", lambda *a, **k: Response())
        item = DnsdistBlocklist(id=1, name="l", url="https://93.184.215.14/l.txt")
        with pytest.raises(ValueError):
            dm.fetch_blocklist(item, str(tmp_path))
        assert "not a public address" in item.last_error

    def test_connects_to_the_checked_address(self, monkeypatch, tmp_path):
        """A second DNS answer cannot redirect the download (DNS rebinding)."""
        answers = iter(["93.184.215.14", "127.0.0.1"])

        def fake_getaddrinfo(host, port, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port))]

        class Response:
            is_redirect = False

            def raise_for_status(self):
                pass

            def iter_content(self, size):
                return [b"ads.example.com\n"]

        seen = {}

        def fake_get(session, url, headers, **kwargs):
            seen["url"], seen["host"] = url, headers["Host"]
            seen["adapter"] = session.get_adapter(url)
            return Response()

        monkeypatch.setattr(dm.socket, "getaddrinfo", fake_getaddrinfo)
        monkeypatch.setattr(dm.requests.Session, "get", fake_get)
        item = DnsdistBlocklist(id=1, name="l", url="https://lists.example.com/l.txt?x=1")
        assert dm.fetch_blocklist(item, str(tmp_path)) == 1
        assert seen["url"] == "https://93.184.215.14/l.txt?x=1"
        assert seen["host"] == "lists.example.com"
        assert seen["adapter"]._hostname == "lists.example.com"

    def test_falls_back_to_the_next_checked_address(self, monkeypatch, tmp_path):
        lookups = []

        def fake_getaddrinfo(host, port, **kwargs):
            lookups.append(host)
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.15", port)),
            ]

        class Response:
            is_redirect = False

            def raise_for_status(self):
                pass

            def iter_content(self, size):
                return [b"ads.example.com\n"]

        tried = []

        def fake_get(session, url, headers, **kwargs):
            tried.append(url)
            if "93.184.215.14" in url:
                raise dm.requests.ConnectionError("unreachable")
            return Response()

        monkeypatch.setattr(dm.socket, "getaddrinfo", fake_getaddrinfo)
        monkeypatch.setattr(dm.requests.Session, "get", fake_get)
        item = DnsdistBlocklist(id=1, name="l", url="https://lists.example.com/l.txt")
        assert dm.fetch_blocklist(item, str(tmp_path)) == 1
        assert tried == ["https://93.184.215.14/l.txt", "https://93.184.215.15/l.txt"]
        assert lookups == ["lists.example.com"]

    def test_proxy_pool_verifies_the_list_hostname(self):
        adapter = dm._PinnedHostAdapter("lists.example.com")
        manager = adapter.proxy_manager_for("http://proxy.test:3128")
        assert manager.connection_pool_kw["server_hostname"] == "lists.example.com"
        assert manager.connection_pool_kw["assert_hostname"] == "lists.example.com"


class TestNatSources:
    """DNS_NAT_SOURCE: a rewritten client address is never trusted as private."""

    def test_nat_source_is_carved_out_of_recursion(self):
        lua = dm.render(state(recursive_networks=["192.168.0.0/16"], nat_sources=["192.168.127.1"]))
        assert 'pdnsRecursive:addMask("!" .. m)' in lua
        assert '"192.168.127.1/32"' in lua

    def test_nat_source_is_rate_limited_despite_exclusions(self):
        settings = dm.merged_settings({})
        settings["dynblocks"].update(enabled=True, query_rate=50, exclude=["192.168.0.0/16"])
        lua = dm.render(state(settings=settings, nat_sources=["192.168.127.1", "fd00::1"]))
        assert 'pdnsDynBlocks:excludeRange({"192.168.0.0/16"})' in lua
        assert 'pdnsDynBlocks:includeRange({"192.168.127.1/32", "fd00::1/128"})' in lua

    def test_no_nat_source_renders_nothing_extra(self):
        lua = dm.render(state())
        assert "includeRange" not in lua
        assert '"!"' not in lua

    def test_bad_nat_source_is_rejected(self):
        with pytest.raises(dm.ManagedConfigError, match="DNS_NAT_SOURCE"):
            dm.render(state(nat_sources=["10.0.0.0/8"]))

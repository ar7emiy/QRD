import socket
import ssl
import threading

from qrd import tls


def test_local_ca_handshake_passes_strict_verification(tmp_path):
    paths = tls.ensure(tmp_path, ["lab", "localhost"])
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(paths["cert"], paths["key"])
    client_ctx = ssl.create_default_context(cafile=str(paths["bundle"]))
    client_ctx.verify_flags |= ssl.VERIFY_X509_STRICT

    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve():
        conn, _ = listener.accept()
        with server_ctx.wrap_socket(conn, server_side=True) as s:
            s.sendall(b"ok")

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    with socket.create_connection(("127.0.0.1", port)) as raw:
        with client_ctx.wrap_socket(raw, server_hostname="lab") as s:
            assert s.recv(2) == b"ok"
    t.join(5)
    listener.close()


def test_services_share_one_ca_and_get_their_own_certificates(tmp_path):
    lab = tls.ensure(tmp_path, ["lab", "localhost"], name="lab")
    ca_before = lab["ca"].read_bytes()
    studio = tls.ensure(tmp_path, ["studio", "localhost"], name="studio")
    assert studio["ca"].read_bytes() == ca_before                 # CA created once, then reused
    assert studio["cert"] != lab["cert"] and lab["cert"].exists() and studio["cert"].exists()
    again = tls.ensure(tmp_path, ["lab", "localhost"], name="lab")
    assert again["cert"].read_bytes() == lab["cert"].read_bytes()  # existing valid cert kept

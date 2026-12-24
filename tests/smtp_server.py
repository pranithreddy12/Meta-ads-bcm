"""A real SMTP conversation on localhost: STARTTLS, login, message. Stores what arrived."""

import socketserver
import ssl
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def certificate(folder: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    built = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert, secret = folder / "cert.pem", folder / "key.pem"
    cert.write_bytes(built.public_bytes(serialization.Encoding.PEM))
    secret.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert, secret


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, cert: Path, key: Path) -> None:
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(cert, key)
        self.messages: list[str] = []
        self.logins: list[str] = []
        super().__init__(("localhost", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Handler(socketserver.BaseRequestHandler):
    server: Server

    def handle(self) -> None:
        sock = self.request
        stream = sock.makefile("rb")

        def say(line: str) -> None:
            sock.sendall(f"{line}\r\n".encode())

        try:
            say("220 localhost")
            while raw := stream.readline():
                command = raw.decode().strip()
                verb = command.split(" ")[0].upper()
                if verb == "EHLO":
                    say("250-localhost\r\n250-STARTTLS\r\n250 AUTH PLAIN")
                elif verb == "STARTTLS":
                    say("220 go")
                    sock = self.server.tls.wrap_socket(sock, server_side=True)
                    stream = sock.makefile("rb")
                elif verb == "AUTH":
                    self.server.logins.append(command)
                    say("235 ok")
                elif verb == "DATA":
                    say("354 send")
                    lines = []
                    while (line := stream.readline()) not in (b".\r\n", b""):
                        lines.append(line.decode())
                    self.server.messages.append("".join(lines))
                    say("250 queued")
                elif verb == "QUIT":
                    say("221 bye")
                    return
                else:
                    say("250 ok")
        except OSError:
            return  # the client refused our certificate

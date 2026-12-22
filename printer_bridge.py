"""Local Tuck Shop Print Bridge — connects a Vercel-hosted portal to a LAN IP printer.

Run this on the Tuck Shop Windows/Mac/Linux PC that shares a Wi-Fi or Ethernet
network with your printer:

    python printer_bridge.py --server https://your-site.vercel.app --token tuckshop-bridge-2026 --printer-ip 192.168.1.50

It polls the portal outbound over HTTPS and forwards queued PDFs directly to
your local printer's IP address (Raw TCP port 9100 or IPP port 631).
"""

from __future__ import annotations

import argparse
import json
import socket
import struct
import time
import urllib.error
import urllib.request


def _ipp_attr(tag: int, name: str, value: bytes) -> bytes:
    name_b = name.encode("utf-8")
    return struct.pack(">BH", tag, len(name_b)) + name_b + struct.pack(">H", len(value)) + value


def build_ipp_print_job(pdf_bytes: bytes, printer_uri: str, job_name: str, copies: int = 1) -> bytes:
    header = struct.pack(">BBHI", 1, 1, 0x0002, 1)
    op_attrs = (
        b"\x01"
        + _ipp_attr(0x47, "attributes-charset", b"utf-8")
        + _ipp_attr(0x48, "attributes-natural-language", b"en")
        + _ipp_attr(0x45, "printer-uri", printer_uri.encode("utf-8"))
        + _ipp_attr(0x42, "job-name", job_name[:120].encode("utf-8", errors="replace"))
        + _ipp_attr(0x49, "document-format", b"application/pdf")
    )
    job_attrs = b"\x02" + _ipp_attr(0x21, "copies", struct.pack(">i", max(1, copies)))
    return header + op_attrs + job_attrs + b"\x03" + pdf_bytes


def check_local_printer_online(host: str, port: int, timeout: float = 2.0) -> tuple[bool, str]:
    if not host:
        return False, "No printer IP configured."
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"Printer {host}:{port} is online and ready via Local Print Bridge."
    except OSError as exc:
        return False, f"Printer {host}:{port} unreachable from shop PC ({exc})."


def send_to_local_printer(
    host: str,
    port: int,
    protocol: str,
    ipp_path: str,
    pdf_bytes: bytes,
    job_name: str,
    copies: int = 1,
) -> tuple[bool, str]:
    if protocol == "ipp":
        clean_path = ipp_path if ipp_path.startswith("/") else f"/{ipp_path}"
        http_url = f"http://{host}:{port}{clean_path}"
        printer_uri = f"ipp://{host}:{port}{clean_path}"
        payload = build_ipp_print_job(pdf_bytes, printer_uri, job_name, copies=copies)
        req = urllib.request.Request(
            http_url,
            data=payload,
            headers={"Content-Type": "application/ipp"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp_bytes = resp.read()
                if len(resp_bytes) >= 4:
                    status_code = struct.unpack(">H", resp_bytes[2:4])[0]
                    if status_code >= 0x0400:
                        return False, f"IPP error 0x{status_code:04x}"
                return True, f"Printed via IPP to {host}:{port}{clean_path}"
        except Exception as exc:
            return False, f"IPP error: {exc}"

    try:
        with socket.create_connection((host, port), timeout=10) as sock:
            for _ in range(max(1, copies)):
                sock.sendall(pdf_bytes)
        return True, f"Printed {copies} copy/copies via Raw TCP {host}:{port}"
    except Exception as exc:
        return False, f"Raw TCP error: {exc}"


def fetch_json(url: str, token: str, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"X-Bridge-Token": token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        url,
        data=data,
        headers=headers,
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_bytes(url: str, token: str) -> bytes:
    req = urllib.request.Request(url, headers={"X-Bridge-Token": token}, method="GET")
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def main() -> None:
    parser = argparse.ArgumentParser(description="Jain University Tuck Shop Local Print Bridge")
    parser.add_argument("--server", required=True, help="Portal URL (e.g. https://your-app.vercel.app or http://127.0.0.1:5000)")
    parser.add_argument("--token", required=True, help="Bridge token shown in Owner Dashboard -> Printer Setup")
    parser.add_argument("--printer-ip", default="", help="Override printer IP (defaults to IP saved in Owner Dashboard)")
    parser.add_argument("--printer-port", type=int, default=0, help="Override printer port (e.g. 9100 or 631)")
    parser.add_argument("--protocol", choices=["", "raw_9100", "ipp"], default="", help="Override protocol")
    parser.add_argument("--interval", type=float, default=3.0, help="Poll interval in seconds (default 3)")
    args = parser.parse_args()

    base_url = args.server.rstrip("/")
    print(f"[Bridge] Polling {base_url} every {args.interval}s ...")

    last_hb_at = 0.0
    while True:
        try:
            res = fetch_json(f"{base_url}/api/bridge/next-job", args.token)
            job = res.get("job")

            # Report live printer status heartbeat at least every 10 seconds
            now = time.monotonic()
            if now - last_hb_at >= 10.0:
                hb_host = args.printer_ip or (job.get("printer_ip", "") if job else "")
                hb_proto = args.protocol or (job.get("protocol", "") if job else "") or "raw_9100"
                hb_port = args.printer_port or (int(job.get("printer_port") or 0) if job else 0) or (631 if hb_proto == "ipp" else 9100)
                if hb_host:
                    is_up, hb_msg = check_local_printer_online(hb_host, hb_port)
                else:
                    is_up, hb_msg = True, "Local Print Bridge connected (pass --printer-ip to verify LAN printer)"
                try:
                    fetch_json(
                        f"{base_url}/api/bridge/heartbeat",
                        args.token,
                        payload={"online": is_up, "message": hb_msg},
                    )
                    last_hb_at = now
                except Exception:
                    pass

            if job:
                host = args.printer_ip or job.get("printer_ip", "")
                protocol = args.protocol or job.get("protocol") or "raw_9100"
                port = args.printer_port or int(job.get("printer_port") or (631 if protocol == "ipp" else 9100))
                ipp_path = job.get("ipp_path") or "/ipp/print"

                print(f"[Bridge] Printing #{job['pickup_code']} ({job['original_filename']}) -> {host}:{port} [{protocol}]")
                if not host:
                    ok, msg = False, "No printer IP configured."
                else:
                    pdf_bytes = fetch_bytes(f"{base_url}{job['pdf_url']}", args.token)
                    ok, msg = send_to_local_printer(
                        host=host,
                        port=port,
                        protocol=protocol,
                        ipp_path=ipp_path,
                        pdf_bytes=pdf_bytes,
                        job_name=f"#{job['pickup_code']} {job['original_filename']}",
                        copies=int(job.get("copies") or 1),
                    )
                print(f"[Bridge] Result: {'OK' if ok else 'FAILED'} - {msg}")
                fetch_json(
                    f"{base_url}/api/bridge/queue/{job['queue_id']}/result",
                    args.token,
                    payload={"ok": ok, "message": msg},
                )
        except urllib.error.HTTPError as exc:
            print(f"[Bridge] HTTP {exc.code}: {exc.reason}")
        except Exception as exc:
            print(f"[Bridge] Poll error: {exc}")

        time.sleep(max(1.0, args.interval))


if __name__ == "__main__":
    main()

"""Check the four formula post-install outcomes in the ordinary factory or cold clone."""
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import sys
import tempfile

PREFIX = Path("/opt/homebrew")


def run(*command, source=None):
    return subprocess.run(command, input=source, capture_output=True, check=True, timeout=420, text=True).stdout.strip()


def check(ok, message):
    if not ok:
        raise ValueError(message)


def certificates(path):
    pem = path.read_text()
    pattern = r"-----BEGIN CERTIFICATE-----[\s\S]+?-----END CERTIFICATE-----"
    blocks = re.findall(pattern, pem)
    values = {hashlib.sha256(ssl.PEM_cert_to_DER_cert(block)).hexdigest() for block in blocks}
    check(values and len(values) == len(blocks) and not re.sub(pattern, "", pem).strip(), "Invalid public certificate bundle")
    return values


def verify(selection):
    formulae = [entry["formula"] for entry in selection["payloads"]]
    names = {f["name"]:f["version"] for f in formulae if f["hasPostInstall"]}
    python, = [n for n in names if n.startswith("python@")]
    openssl, = [n for n in names if n.startswith("openssl@")]
    check(set(names) == {"ca-certificates", "gcc", python, openssl}, "Unexpected post-install selection")
    ca = PREFIX / "etc/ca-certificates/cert.pem"
    link = PREFIX / "etc" / openssl / "cert.pem"
    check(os.readlink(link) == str(ca), "OpenSSL certificate link mismatch")
    ssl_bin = PREFIX / "opt" / openssl / "bin/openssl"
    check(run(ssl_bin, "version").split()[1] == names[openssl], "OpenSSL version mismatch")
    py = ".".join(names[python].split(".")[:2])
    pyroot = PREFIX / "opt" / python
    scripts = pyroot / f"Frameworks/Python.framework/Versions/{py}/lib/python{py}/venv/scripts"
    items = list(scripts.rglob("*"))
    check(items and all(p.stat().st_mode & stat.S_IWUSR for p in items), "Python venv permissions differ")
    with tempfile.TemporaryDirectory(prefix="bottle-postinstall-") as tmp:
        scratch = Path(tmp)
        public = PREFIX / "opt/ca-certificates"
        run(public / "libexec/post-install", public / "share/ca-certificates/cacert.pem", scratch / "cert.pem")
        certs = certificates(ca)
        check(certs == certificates(scratch/"cert.pem"), "Different public root certificate set")
        venv = scratch / "venv"
        run(pyroot / f"bin/python{py}", "-I", "-m", "venv", "--without-pip", venv)
        check(run(venv / "bin/python", "-I", "-c", "import sys; print(sys.prefix!=sys.base_prefix)") == "True",
              "Python virtual environment is not usable")
        gcc = PREFIX / "opt/gcc/bin" / ("gcc-" + names["gcc"].split(".")[0])
        run(gcc, "-x", "c", "-", "-o", scratch / "probe", source='int main(void) { return 0; }\n')
        run(scratch / "probe")
    return {"ca-certificates":{"validatedPublicCertificates":len(certs)}, openssl:{"certificateLink":str(ca)},
            python:{"venvTest":True, "writableVenvScriptEntries":len(items)},
            "gcc":{"postInstallOnDarwin":"no-op","compiledAndExecuted":True}}


if __name__ == "__main__":
    print(json.dumps(verify(json.loads(Path(sys.argv[1]).read_bytes())), sort_keys=True))

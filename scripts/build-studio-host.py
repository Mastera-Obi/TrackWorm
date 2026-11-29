"""Build the small WinForms window against the pinned Microsoft WebView2 SDK."""

import argparse
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import urllib.request
import zipfile


VERSION = "1.0.2903.40"
DIGEST = "ef128016dd1e51c59178c827ed5b8aa3322c57afa8675d930f8109505542ad74"
SDK = f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{VERSION}/microsoft.web.webview2.{VERSION}.nupkg"
ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    dest = args.output.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    args.cache.mkdir(parents=True, exist_ok=True)
    package = args.cache / "webview2.nupkg"
    if not package.is_file() or sha256(package.read_bytes()).hexdigest() != DIGEST:
        with urllib.request.urlopen(SDK, timeout=60) as reply:
            payload = reply.read(16 * 1024 * 1024)
        if sha256(payload).hexdigest() != DIGEST:
            raise ValueError("WebView2 SDK hash mismatch")
        package.write_bytes(payload)
    with zipfile.ZipFile(package) as sdk:
        for member in ("lib/net462/Microsoft.Web.WebView2.Core.dll",
                       "lib/net462/Microsoft.Web.WebView2.WinForms.dll",
                       "runtimes/win-x64/native/WebView2Loader.dll"):
            (dest / Path(member).name).write_bytes(sdk.read(member))
    compiler = Path(os.environ["WINDIR"], "Microsoft.NET/Framework64/v4.0.30319/csc.exe")
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/codepage:65001",
                    "/optimize+", "/out:" + str(dest / "StudioHost.exe"),
                    "/win32icon:" + str(ROOT / "windows/TrackWorkbench.ico"),
                    "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
                    "/reference:" + str(dest / "Microsoft.Web.WebView2.Core.dll"),
                    "/reference:" + str(dest / "Microsoft.Web.WebView2.WinForms.dll"),
                    str(ROOT / "windows/StudioHost.cs")], check=True)


if __name__ == "__main__":
    main()

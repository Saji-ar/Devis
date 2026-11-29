"""Export PDF fidele a la mise en page Excel via LibreOffice headless.

LibreOffice (`soffice`) convertit le .xlsx en .pdf en conservant la mise en page
(polices, bordures, logo, zone d'impression). Fonctionne sur Raspberry Pi (ARM).
Installation Pi : sudo apt-get install libreoffice-calc
"""
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

# Profil LibreOffice PERSISTANT (reutilise entre conversions) : evite le bootstrap d'un
# nouveau profil a chaque appel (~1-2 s gagnees). Un verrou serialise les conversions
# pour que le profil partage reste sain (usage mono-utilisateur).
_LO_PROFILE = Path(tempfile.gettempdir()) / "devis_lo_profile"
_LO_LOCK = threading.Lock()


def _find_soffice() -> str:
    for name in ("soffice", "libreoffice"):
        path = shutil.which(name)
        if path:
            return path
    # Emplacements courants (macOS / Linux)
    for candidate in (
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        "/usr/bin/soffice",
        "/opt/homebrew/bin/soffice",
    ):
        if Path(candidate).exists():
            return candidate
    raise RuntimeError(
        "LibreOffice introuvable. Installez-le (Pi: sudo apt-get install libreoffice-calc)."
    )


def xlsx_to_pdf(xlsx_path: Path, out_dir: Path | None = None) -> Path:
    """Convertit un .xlsx en .pdf. Retourne le chemin du PDF genere."""
    soffice = _find_soffice()
    xlsx_path = Path(xlsx_path)
    out_dir = Path(out_dir) if out_dir else xlsx_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    # Profil persistant + verrou : conversions plus rapides et serialisees (pas de conflit).
    _LO_PROFILE.mkdir(parents=True, exist_ok=True)
    with _LO_LOCK:
        result = subprocess.run(
            [
                soffice, "--headless", "--norestore",
                f"-env:UserInstallation=file://{_LO_PROFILE}",
                "--convert-to", "pdf", "--outdir", str(out_dir),
                str(xlsx_path),
            ],
            capture_output=True, text=True, timeout=120,
        )
    pdf_path = out_dir / (xlsx_path.stem + ".pdf")
    if not pdf_path.exists():
        raise RuntimeError(
            f"Echec conversion PDF.\nstdout: {result.stdout}\nstderr: {result.stderr}"
        )
    return pdf_path


def save_pdf_beside(xlsx_path) -> Path | None:
    """Genere et sauvegarde le PDF a cote du .xlsx (meme dossier, meme nom).

    Utilise a l'enregistrement d'un devis/facture pour materialiser le PDF dans
    OneDrive. Ne leve pas : retourne None si la conversion echoue (le bouton PDF
    n'apparaitra simplement pas).
    """
    xlsx_path = Path(xlsx_path)
    try:
        return xlsx_to_pdf(xlsx_path, out_dir=xlsx_path.parent)
    except Exception:
        return None

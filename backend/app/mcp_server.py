"""Serveur MCP embarque : outils pour consulter et creer devis / factures.

Expose via l'app FastAPI sous /mcp (transport streamable-http), protege par un
jeton Bearer. Permet a Claude de naviguer dans l'historique, retrouver les prix
habituels, et creer des devis / factures.
"""
import base64
import json
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import BlobResourceContents, EmbeddedResource
from sqlmodel import Session, select

from .db import engine
from .models import Client, Devis, DevisVersion, Facture
from .schemas import DevisData, FactureData, LigneDevis
from . import facture_service, storage, excel_service, pdf_service

# streamable_http_path="/" : l'app MCP sert a sa racine ; montee sous /mcp dans main.py,
# l'URL publique est donc .../mcp (pas .../mcp/mcp).
# transport_security : la protection anti-DNS-rebinding de FastMCP n'autorise que
# localhost par defaut et renverrait "421 Invalid Host header" derriere notre nom de
# domaine public. On la desactive : l'acces est deja protege par Cloudflare Tunnel +
# le jeton Bearer (voir _BearerAuth dans main.py).
mcp = FastMCP(
    "devis-traiteur",
    stateless_http=True,
    streamable_http_path="/",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


def _lignes_from(raw) -> list[LigneDevis]:
    """Convertit une liste de dict {produit, quantite, prix_unit_ht, tva_pct} en LigneDevis."""
    out = []
    for l in raw or []:
        out.append(LigneDevis(
            produit=str(l.get("produit", "")).strip(),
            quantite=float(l.get("quantite", 1) or 0),
            prix_unit_ht=float(l.get("prix_unit_ht", 0) or 0),
            tva_pct=float(l.get("tva_pct", 10) or 0),
        ))
    return out


def _facture_lignes(f: Facture) -> list[dict]:
    if not f.data_json:
        return []
    try:
        return json.loads(f.data_json).get("lignes", [])
    except Exception:
        return []


# ============================ LECTURE ============================

@mcp.tool()
def lister_clients() -> list[dict]:
    """Liste tous les clients (nom, telephone, email, adresse)."""
    with Session(engine) as s:
        return [{
            "id": c.id, "nom": c.nom, "telephone": c.telephone, "email": c.email,
            "adresse_1": c.adresse_1, "adresse_2": c.adresse_2,
        } for c in s.exec(select(Client).order_by(Client.nom)).all()]


@mcp.tool()
def lister_factures(annee: int | None = None, client: str | None = None,
                    impayees: bool = False, limite: int = 50) -> list[dict]:
    """Liste les factures, filtrables par annee, nom de client (partiel), et non payees.

    annee : ex. 2026. client : fragment du nom (insensible a la casse). impayees : True
    pour ne garder que les factures non payees. limite : nombre max (defaut 50).
    """
    with Session(engine) as s:
        rows = s.exec(select(Facture).order_by(Facture.numero.desc())).all()
        out = []
        for f in rows:
            if annee and not f.numero.startswith(str(annee)):
                continue
            if impayees and f.statut_paye:
                continue
            c = s.get(Client, f.client_id)
            if client and client.lower() not in ((c.nom if c else "") or "").lower():
                continue
            out.append({
                "numero": f.numero, "client": c.nom if c else "",
                "date": f.date_facture.isoformat() if f.date_facture else "",
                "echeance": f.date_echeance.isoformat() if f.date_echeance else "",
                "ttc": f.montant_ttc, "ht": f.montant_ht, "paye": f.statut_paye,
            })
            if len(out) >= limite:
                break
        return out


@mcp.tool()
def get_facture(numero: str) -> dict:
    """Detail d'une facture (client, dates, lignes, montants) par son numero (ex. 2026015)."""
    with Session(engine) as s:
        f = s.exec(select(Facture).where(Facture.numero == numero)).first()
        if not f:
            return {"error": f"Facture {numero} introuvable"}
        c = s.get(Client, f.client_id)
        return {
            "numero": f.numero, "client": c.nom if c else "", "paye": f.statut_paye,
            "date": f.date_facture.isoformat() if f.date_facture else "",
            "echeance": f.date_echeance.isoformat() if f.date_echeance else "",
            "ht": f.montant_ht, "tva": f.montant_tva, "ttc": f.montant_ttc,
            "lignes": _facture_lignes(f),
        }


@mcp.tool()
def lister_devis(client: str | None = None, limite: int = 50) -> list[dict]:
    """Liste les devis (reference, client, statut, dernier montant). Filtrable par client."""
    with Session(engine) as s:
        rows = s.exec(select(Devis).order_by(Devis.created_at.desc())).all()
        out = []
        for d in rows:
            c = s.get(Client, d.client_id)
            if client and client.lower() not in ((c.nom if c else "") or "").lower():
                continue
            last = s.exec(select(DevisVersion).where(DevisVersion.devis_id == d.id)
                          .order_by(DevisVersion.version_no.desc())).first()
            out.append({
                "reference": d.reference, "client": c.nom if c else "", "statut": d.statut,
                "ttc": last.montant_ttc if last else 0,
            })
            if len(out) >= limite:
                break
        return out


@mcp.tool()
def get_devis(reference: str) -> dict:
    """Detail d'un devis (derniere version : lignes, montants) par sa reference."""
    with Session(engine) as s:
        d = s.exec(select(Devis).where(Devis.reference == reference)).first()
        if not d:
            return {"error": f"Devis {reference} introuvable"}
        c = s.get(Client, d.client_id)
        last = s.exec(select(DevisVersion).where(DevisVersion.devis_id == d.id)
                      .order_by(DevisVersion.version_no.desc())).first()
        lignes = json.loads(last.data_json).get("lignes", []) if last and last.data_json else []
        return {
            "reference": d.reference, "client": c.nom if c else "", "statut": d.statut,
            "version": last.version_no if last else 0,
            "ttc": last.montant_ttc if last else 0, "lignes": lignes,
        }


# ============================ TELECHARGEMENT ============================

_MIME = {
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def _norm_format(fmt: str) -> str:
    """'excel'/'xls'/'xlsx' -> 'xlsx', tout le reste -> 'pdf'."""
    return "xlsx" if (fmt or "").lower() in ("excel", "xlsx", "xls") else "pdf"


def _file_resource(path: Path, fmt: str) -> EmbeddedResource:
    """Fichier -> contenu telechargeable (blob base64 + type MIME)."""
    return EmbeddedResource(type="resource", resource=BlobResourceContents(
        uri=f"file:///{path.name}", mimeType=_MIME[fmt],
        blob=base64.b64encode(path.read_bytes()).decode(),
    ))


def _download(xlsx: Path, fmt: str):
    """Renvoie le xlsx, ou le PDF (genere a la demande s'il manque)."""
    if not xlsx.exists():
        return {"error": f"Fichier introuvable sur le disque : {xlsx.name}"}
    if fmt == "xlsx":
        return _file_resource(xlsx, "xlsx")
    pdf = storage.pdf_for(xlsx)
    if not pdf.exists() and pdf_service.save_pdf_beside(xlsx) is None:
        return {"error": "Echec de la generation du PDF"}
    return _file_resource(pdf, "pdf")


@mcp.tool()
def telecharger_facture(numero: str, format: str = "pdf"):
    """Telecharge le fichier d'une facture. format : 'pdf' (defaut) ou 'excel'.

    Le PDF est genere a la demande s'il n'existe pas encore. Retourne le fichier
    en contenu telechargeable (ou {error: ...} si la facture est introuvable).
    """
    with Session(engine) as s:
        f = s.exec(select(Facture).where(Facture.numero == numero)).first()
        if not f or not f.file_path:
            return {"error": f"Facture {numero} introuvable"}
        return _download(Path(f.file_path), _norm_format(format))


@mcp.tool()
def telecharger_devis(reference: str, format: str = "pdf"):
    """Telecharge le fichier d'un devis (derniere version). format : 'pdf' (defaut)
    ou 'excel'. Le PDF est genere a la demande s'il n'existe pas encore."""
    with Session(engine) as s:
        d = s.exec(select(Devis).where(Devis.reference == reference)).first()
        if not d:
            return {"error": f"Devis {reference} introuvable"}
        last = s.exec(select(DevisVersion).where(DevisVersion.devis_id == d.id)
                      .order_by(DevisVersion.version_no.desc())).first()
        if not last or not last.file_path:
            return {"error": f"Aucun fichier pour le devis {reference}"}
        return _download(Path(last.file_path), _norm_format(format))


# ============================ PRIX HABITUELS ============================

def _collect_lignes():
    """Toutes les lignes de toutes les factures : (produit, prix_unit_ht, tva_pct, date)."""
    items = []
    with Session(engine) as s:
        for f in s.exec(select(Facture)).all():
            for l in _facture_lignes(f):
                p = str(l.get("produit", "")).strip()
                if p:
                    items.append((p, float(l.get("prix_unit_ht", 0) or 0),
                                  float(l.get("tva_pct", 0) or 0),
                                  f.date_facture.isoformat() if f.date_facture else ""))
    return items


@mcp.tool()
def rechercher_produit(terme: str, limite: int = 30) -> list[dict]:
    """Cherche dans l'historique des lignes de facture les produits contenant `terme`.

    Retourne les occurrences (produit, prix HT, TVA, date) les plus recentes d'abord.
    """
    t = terme.lower().strip()
    rows = [l for l in _collect_lignes() if t in l[0].lower()]
    rows.sort(key=lambda x: x[3], reverse=True)
    return [{"produit": p, "prix_unit_ht": pu, "tva_pct": tv, "date": d}
            for (p, pu, tv, d) in rows[:limite]]


@mcp.tool()
def prix_habituel(produit: str) -> dict:
    """Prix habituel d'un produit d'apres l'historique : prix le plus frequent, dernier
    prix pratique, min/max, TVA habituelle, nombre d'occurrences."""
    t = produit.lower().strip()
    rows = [l for l in _collect_lignes() if t in l[0].lower()]
    if not rows:
        return {"produit": produit, "trouve": False, "occurrences": 0}
    prix = [r[1] for r in rows]
    tvas = [r[2] for r in rows]
    rows_by_date = sorted(rows, key=lambda x: x[3], reverse=True)
    return {
        "produit": produit, "trouve": True, "occurrences": len(rows),
        "prix_le_plus_frequent": Counter(prix).most_common(1)[0][0],
        "dernier_prix": rows_by_date[0][1], "derniere_date": rows_by_date[0][3],
        "prix_min": min(prix), "prix_max": max(prix),
        "tva_habituelle": Counter(tvas).most_common(1)[0][0],
        "exemples_libelles": list(dict.fromkeys(r[0] for r in rows_by_date))[:5],
    }


# ============================ CREATION ============================

@mcp.tool()
def creer_facture(client_nom: str, lignes: list[dict], date_facture: str | None = None,
                  echeance: str | None = None, date_prestation: str | None = None) -> dict:
    """Cree une facture pour un client (cree le client s'il n'existe pas).

    lignes : liste de {produit, quantite, prix_unit_ht, tva_pct}. date_facture / echeance /
    date_prestation : AAAA-MM-JJ (optionnels ; echeance par defaut = date + 30 jours).
    """
    with Session(engine) as s:
        client = facture_service.get_or_create_client(s, client_nom)
        numero = facture_service.next_numero(s)
        df = date.fromisoformat(date_facture) if date_facture else date.today()
        ech = date.fromisoformat(echeance) if echeance else df + timedelta(days=30)
        fac = Facture(numero=numero, client_id=client.id, date_facture=df, date_echeance=ech)
        s.add(fac); s.commit(); s.refresh(fac)
        data = FactureData(numero=numero, date_facture=df, date_echeance=ech,
                           date_prestation=date.fromisoformat(date_prestation) if date_prestation else None,
                           lignes=_lignes_from(lignes))
        facture_service.save_facture(s, fac, data)
        return {"numero": numero, "facture_id": fac.id, "client": client.nom,
                "ht": data.total_ht(), "ttc": data.total_ttc()}


@mcp.tool()
def creer_facture_depuis_devis(reference: str) -> dict:
    """Cree une facture a partir d'un devis existant (reprend ses lignes, marque le devis 'facture')."""
    with Session(engine) as s:
        d = s.exec(select(Devis).where(Devis.reference == reference)).first()
        if not d:
            return {"error": f"Devis {reference} introuvable"}
        fac = facture_service.create_from_devis(s, d)
        return {"numero": fac.numero, "facture_id": fac.id, "ttc": fac.montant_ttc}


def _devis_reference(s: Session, nom: str, ref_date: date) -> str:
    base = storage.canonical_reference(f"{ref_date:%Y%m%d}_{nom}")
    ref, i = base, 2
    while s.exec(select(Devis).where(Devis.reference == ref)).first():
        ref = f"{base} ({i})"; i += 1
    return ref


@mcp.tool()
def creer_devis(client_nom: str, lignes: list[dict], titre: str | None = None,
                date_prestation: str | None = None) -> dict:
    """Cree un devis (v1) pour un client (cree le client s'il n'existe pas).

    lignes : liste de {produit, quantite, prix_unit_ht, tva_pct}. titre : nom du devis
    (sert a la reference). date_prestation : AAAA-MM-JJ (optionnel).
    """
    with Session(engine) as s:
        client = facture_service.get_or_create_client(s, client_nom)
        dp = date.fromisoformat(date_prestation) if date_prestation else None
        ref = _devis_reference(s, titre or client.nom, dp or date.today())
        devis = Devis(client_id=client.id, titre=titre or client.nom, reference=ref)
        s.add(devis); s.commit(); s.refresh(devis)
        data = DevisData(date_devis=date.today(), date_prestation=dp,
                         client_nom=client.nom, client_tel=client.telephone or "",
                         client_email=client.email or "", lignes=_lignes_from(lignes))
        path = storage.version_path(ref, 1, data.date_devis)
        excel_service.write_devis(data, path)
        v = DevisVersion(devis_id=devis.id, version_no=1, date_version=data.date_devis,
                         file_path=str(path), file_hash=storage.file_hash(path),
                         montant_ht=data.total_ht(), montant_tva=data.total_tva(),
                         montant_ttc=data.total_ttc(), data_json=data.model_dump_json(), origin="app")
        s.add(v); s.commit(); s.refresh(v)
        return {"reference": ref, "devis_id": devis.id, "ht": data.total_ht(), "ttc": data.total_ttc()}

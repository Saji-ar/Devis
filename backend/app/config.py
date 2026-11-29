"""Configuration de l'application, chargee depuis les variables d'environnement / .env."""
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    data_dir: str = "../data"
    devis_subdir: str = "devis"
    factures_subdir: str = "factures"       # dossier plat : DATA_DIR/factures/AAAANNN.xlsx
    clients_xlsx_name: str = "clients.xlsx"          # export des clients
    suivi_xlsx_name: str = "suivi_factures.xlsx"     # registre de suivi des factures
    template_path: str = "../data/templates/template_devis.xlsx"
    # Template des factures. Vide = reutilise le template des devis (template_path).
    facture_template_path: str = ""
    database_url: str = "sqlite:///./devis.db"
    cors_origins: str = "http://localhost:5173,http://localhost:4173"
    # Dossier contenant d'anciens .xlsx a importer (bouton "Importer d'anciens devis").
    # Vide = fonction desactivee.
    import_source_dir: str = ""
    # Dossier ou sont ecrits les PDF exportes. Vide = <data_dir>/pdf.
    pdf_dir: str = ""

    # --- Securite ---
    # Mot de passe d'acces (en clair dans .env). Vide = aucune protection (mode dev).
    app_password: str = ""
    # Nombre de tentatives ratees autorisees. Au-dela, l'appli se bloque.
    max_login_attempts: int = 10
    # Interrupteur d'activation. Passe a false automatiquement apres trop d'echecs.
    # Pour relancer l'appli : remettre APP_ENABLED=true dans .env puis redemarrer.
    app_enabled: bool = True
    # Fichier verrou de blocage (utilise quand .env n'est pas accessible, ex. Docker).
    # En Docker, placez-le dans un volume persistant (ex. /db/app_locked).
    lock_file: str = "app_locked"
    # Jeton Bearer protegeant le serveur MCP (/mcp). Vide = reutilise le jeton du mot de
    # passe (sha256). Definir un MCP_TOKEN dedie est recommande.
    mcp_token: str = ""

    @property
    def devis_dir(self) -> Path:
        return (Path(self.data_dir) / self.devis_subdir).resolve()

    @property
    def factures_dir(self) -> Path:
        return (Path(self.data_dir) / self.factures_subdir).resolve()

    @property
    def clients_xlsx(self) -> Path:
        return (Path(self.data_dir) / self.clients_xlsx_name).resolve()

    @property
    def suivi_xlsx(self) -> Path:
        return (Path(self.data_dir) / self.suivi_xlsx_name).resolve()

    @property
    def pdf_out_dir(self) -> Path:
        base = Path(self.pdf_dir) if self.pdf_dir else Path(self.data_dir) / "pdf"
        return base.resolve()

    @property
    def template_file(self) -> Path:
        return Path(self.template_path).resolve()

    @property
    def facture_template_file(self) -> Path:
        return Path(self.facture_template_path).resolve() if self.facture_template_path else self.template_file

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


settings = Settings()

# S'assure que les dossiers existent au demarrage.
settings.devis_dir.mkdir(parents=True, exist_ok=True)
settings.factures_dir.mkdir(parents=True, exist_ok=True)
settings.template_file.parent.mkdir(parents=True, exist_ok=True)
settings.pdf_out_dir.mkdir(parents=True, exist_ok=True)

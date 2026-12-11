#!/usr/bin/env python3
"""Controle de projets QGIS : couches qui ne s'ouvrent plus, champs inconnus.

Ouvre chaque projet .qgs/.qgz, ou stocke en base (--base), avec QGIS, sans
affichage et sans rien modifier, puis verifie pour chaque couche PostgreSQL :

- que la couche s'ouvre (table presente, droits suffisants, cle valide),
  vecteur ou raster ;
- pour les couches vecteur, que les champs utilises existent dans la couche :
  style, etiquettes, diagrammes, proprietes definies par les donnees,
  expression d'affichage, infobulle,
  valeurs par defaut, contraintes, champs virtuels, colonnes de la table
  attributaire ;
- que les jointures, les relations et les widgets "Relation de valeur"
  designent des champs qui existent.

A lancer avec le Python de QGIS, sur un poste qui accede a la base (les
couches doivent pouvoir s'ouvrir) :

    "C:\\Program Files\\QGIS 3.40.10\\bin\\python-qgis-ltr.bat" controler_projets.py <racine>
        [--service NOM] [--dbname NOM] [--log FICHIER]
    ... controler_projets.py --liste panel.txt [--service NOM] ...
    ... controler_projets.py --base "service=sig" [--service NOM] ...

--base recoit une connexion (service ou parametres libpq) : tous les projets
des tables qgis_projects de cette base sont controles. Elle se combine avec un
dossier ou une liste. Dans le journal, un projet en base s'ecrit pg:<schema>/<nom>.

--service et --dbname (repetables) limitent le controle aux couches d'une
base. Sans eux, toutes les couches PostgreSQL sont controlees.

Code de sortie : 0 si rien a signaler, 1 sinon.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

try:
    from qgis.core import (
        Qgis,
        QgsApplication,
        QgsAttributeTableConfig,
        QgsDataSourceUri,
        QgsExpression,
        QgsExpressionContext,
        QgsFeatureRequest,
        QgsFields,
        QgsProject,
        QgsProviderRegistry,
        QgsRenderContext,
        QgsVectorLayer,
    )
    from qgis.PyQt.QtCore import QUrl, QUrlQuery
except ImportError:
    sys.exit("Ce script se lance avec le Python de QGIS (python-qgis-ltr.bat ou python-qgis.bat).")

BACKUP_PREFIX = "_backup_"
PG_PROVIDERS = {"postgres", "postgresraster"}
LOG_FIELDS = ["chemin_projet", "id_couche", "nom_couche", "statut", "detail"]
GABARIT_RE = re.compile(r"\[%(.*?)%\]", re.S)
CURRENT_VALUE_RE = re.compile(r"\bcurrent_value\s*\(\s*'((?:[^'\\]|''|\\.)*)'\s*\)")


class Controle:
    def __init__(self, chemin: str, rows: list[dict]):
        self.chemin = chemin
        self.rows = rows
        self.nb = 0

    def signaler(self, couche, statut: str, detail: str) -> None:
        self.nb += 1
        self.rows.append({
            "chemin_projet": self.chemin,
            "id_couche": couche.id() if couche else "",
            "nom_couche": couche.name() if couche else "",
            "statut": statut,
            "detail": detail,
        })


def noms(champs: QgsFields) -> set[str]:
    # QGIS retrouve un champ sans tenir compte de la casse : on fait de meme.
    return {n.lower() for n in champs.names()}


def verifier_champ(nom, champs, ou, couche, ctrl: Controle) -> None:
    if nom and nom.lower() not in champs:
        ctrl.signaler(couche, "champ_inconnu", f"{ou} : {nom}")


def verifier_expression(expr, champs, ou, couche, ctrl: Controle) -> None:
    if not expr or not expr.strip():
        return
    e = QgsExpression(expr)
    if e.hasParserError():
        ctrl.signaler(couche, "expression_invalide", f"{ou} : {e.parserErrorString()} : {expr}")
        return
    for col in e.referencedColumns():
        if col and col != QgsFeatureRequest.ALL_ATTRIBUTES:
            verifier_champ(col, champs, ou, couche, ctrl)


def verifier_attribut(valeur, champs, ou, couche, ctrl: Controle) -> None:
    """Attribut de style : nom de champ s'il en est un, sinon expression."""
    if valeur and valeur.lower() not in champs:
        verifier_expression(valeur, champs, ou, couche, ctrl)


def verifier_proprietes(collection, champs, ou, couche, ctrl: Controle) -> None:
    if collection is None:
        return
    for col in collection.referencedFields(QgsExpressionContext()):
        verifier_champ(col, champs, ou, couche, ctrl)


def verifier_style(couche: QgsVectorLayer, champs, ctrl: Controle) -> None:
    rendu = couche.renderer()
    if rendu is not None:
        if rendu.type() in ("categorizedSymbol", "graduatedSymbol"):
            verifier_attribut(rendu.classAttribute(), champs, "style", couche, ctrl)
        elif rendu.type() == "RuleRenderer":
            for regle in rendu.rootRule().descendants():
                verifier_expression(regle.filterExpression(), champs, "regle de style", couche, ctrl)
        for symbole in rendu.symbols(QgsRenderContext()):
            for calque in symbole.symbolLayers():
                verifier_proprietes(calque.dataDefinedProperties(), champs, "symbole", couche, ctrl)

    etiquettes = couche.labeling()
    if etiquettes is None:
        return
    reglages = []
    if etiquettes.type() == "simple":
        reglages.append((etiquettes.settings(), None))
    elif etiquettes.type() == "rule-based":
        for regle in etiquettes.rootRule().descendants():
            verifier_expression(regle.filterExpression(), champs, "regle d'etiquette", couche, ctrl)
            if regle.settings() is not None:
                reglages.append((regle.settings(), regle))
    for s, _ in reglages:
        if s.isExpression:
            verifier_expression(s.fieldName, champs, "etiquette", couche, ctrl)
        else:
            verifier_champ(s.fieldName, champs, "etiquette", couche, ctrl)
        verifier_proprietes(s.dataDefinedProperties(), champs, "etiquette", couche, ctrl)


def verifier_diagramme(couche: QgsVectorLayer, champs, ctrl: Controle) -> None:
    diagramme = couche.diagramRenderer()
    if diagramme is None:
        return
    for col in diagramme.referencedFields(QgsExpressionContext()):
        if col and col != QgsFeatureRequest.ALL_ATTRIBUTES:
            verifier_champ(col, champs, "diagramme", couche, ctrl)
    reglages = couche.diagramLayerSettings()
    if reglages is not None:
        verifier_proprietes(reglages.dataDefinedProperties(), champs, "diagramme", couche, ctrl)


def verifier_couche(couche: QgsVectorLayer, projet: QgsProject, invalides: set[str], ctrl: Controle) -> None:
    """invalides : couches deja signalees comme invalides, pour ne pas les signaler deux fois."""
    champs = noms(couche.fields())

    verifier_style(couche, champs, ctrl)
    verifier_diagramme(couche, champs, ctrl)
    verifier_expression(couche.displayExpression(), champs, "expression d'affichage", couche, ctrl)
    for m in GABARIT_RE.finditer(couche.mapTipTemplate() or ""):
        verifier_expression(m.group(1), champs, "infobulle", couche, ctrl)

    for i, f in enumerate(couche.fields()):
        verifier_expression(f.defaultValueDefinition().expression(), champs, f"valeur par defaut de {f.name()}", couche, ctrl)
        verifier_expression(f.constraints().constraintExpression(), champs, f"contrainte de {f.name()}", couche, ctrl)
        if couche.fields().fieldOrigin(i) == QgsFields.OriginExpression:
            verifier_expression(couche.expressionField(i), champs, f"champ virtuel {f.name()}", couche, ctrl)

        reglage = couche.editorWidgetSetup(i)
        if reglage.type() == "ValueRelation":
            config = reglage.config()
            liee = projet.mapLayer(config.get("Layer", ""))
            if liee is None:
                ctrl.signaler(couche, "relation_de_valeur_invalide", f"{f.name()} : couche liee absente du projet")
            elif not liee.isValid():
                if liee.id() not in invalides:
                    ctrl.signaler(couche, "relation_de_valeur_invalide", f"{f.name()} : couche liee invalide ({liee.name()})")
            else:
                champs_lies = noms(liee.fields())
                cles = ["Key", "Value", "Group"] + (["OrderByFieldName"] if config.get("OrderByField") else [])
                for cle in cles:
                    verifier_champ(config.get(cle), champs_lies, f"relation de valeur de {f.name()} ({cle})", couche, ctrl)
                for cle in ("Description", "FilterExpression"):
                    verifier_expression(config.get(cle), champs_lies, f"relation de valeur de {f.name()} ({cle})", couche, ctrl)
            # current_value('champ') dans le filtre : champ du formulaire, donc de cette couche.
            for m in CURRENT_VALUE_RE.finditer(config.get("FilterExpression") or ""):
                verifier_champ(m.group(1).replace("''", "'"), champs, f"relation de valeur de {f.name()} (current_value)", couche, ctrl)

    for colonne in couche.attributeTableConfig().columns():
        if colonne.type == QgsAttributeTableConfig.Field:
            verifier_champ(colonne.name, champs, "table attributaire", couche, ctrl)

    for jointure in couche.vectorJoins():
        jointe = jointure.joinLayer()
        if jointe is None:
            ctrl.signaler(couche, "jointure_invalide", f"couche jointe absente : {jointure.joinLayerId()}")
            continue
        verifier_champ(jointure.targetFieldName(), champs, "jointure (champ de la couche)", couche, ctrl)
        if not jointe.isValid():
            if jointe.id() not in invalides:
                ctrl.signaler(couche, "jointure_invalide", f"couche jointe invalide : {jointe.name()}")
        else:
            champs_joints = noms(jointe.fields())
            verifier_champ(jointure.joinFieldName(), champs_joints, f"jointure (champ de {jointe.name()})", couche, ctrl)
            for nom in jointure.joinFieldNamesSubset() or []:
                verifier_champ(nom, champs_joints, f"jointure (champ retenu de {jointe.name()})", couche, ctrl)


def couche_visee(couche, services: set[str], dbnames: set[str]) -> bool:
    if couche.providerType() not in PG_PROVIDERS:
        return False
    if not services and not dbnames:
        return True
    uri = QgsDataSourceUri(couche.source())
    return uri.service() in services or uri.database() in dbnames


def controler_projet(source: str, etiquette: str, services: set[str], dbnames: set[str], rows: list[dict]) -> int:
    """source : chemin du fichier, ou URI de stockage QGIS d'un projet en base."""
    ctrl = Controle(etiquette, rows)
    projet = QgsProject.instance()
    projet.clear()
    # Pas de TrustLayerMetadata : QGIS fait ses controles habituels a l'ouverture
    # (unicite de la cle d'une vue, type de geometrie, SRID).
    drapeaux = Qgis.ProjectReadFlag.DontLoadLayouts | Qgis.ProjectReadFlag.DontLoad3DViews
    if not projet.read(source, drapeaux):
        ctrl.signaler(None, "projet_illisible", projet.error() or "lecture impossible")
        return ctrl.nb

    couches = [c for c in projet.mapLayers().values() if couche_visee(c, services, dbnames)]
    invalides = {c.id() for c in couches if not c.isValid()}
    for couche in couches:
        if not couche.isValid():
            ctrl.signaler(couche, "couche_invalide", QgsDataSourceUri.removePassword(couche.source()))
            continue
        if not isinstance(couche, QgsVectorLayer):  # raster : seule l'ouverture est controlee
            continue
        try:
            verifier_couche(couche, projet, invalides, ctrl)
        except Exception as exc:  # un controle qui plante ne doit pas arreter les autres
            ctrl.signaler(couche, "erreur_controle", f"{exc.__class__.__name__}: {exc}")

    ids = {c.id() for c in couches}
    for relation in projet.relationManager().relations().values():
        couches_rel = {relation.referencingLayerId(), relation.referencedLayerId()}
        # Une relation sur une couche invalide est invalide aussi : la couche est deja signalee.
        if couches_rel & ids and not couches_rel & invalides and not relation.isValid():
            ctrl.signaler(relation.referencingLayer(), "relation_invalide",
                          f"{relation.name()} : {relation.validationError()}")
    projet.clear()
    return ctrl.nb


def collecter_projets(racine: Path | None, liste: Path | None) -> list[Path]:
    if liste is not None:
        chemins = []
        for ligne in liste.read_text(encoding="utf-8-sig").splitlines():
            ligne = ligne.strip()
            if ligne and not ligne.startswith("#"):
                chemins.append(Path(ligne))
        return chemins
    return sorted(
        p for p in list(racine.rglob("*.qgs")) + list(racine.rglob("*.qgz"))
        if not any(part.startswith(BACKUP_PREFIX) for part in p.relative_to(racine).parts)
    )


# Tables qgis_projects (pas les vues : une vue de transition porte le meme nom que la table deplacee)
REQUETE_SCHEMAS_PROJETS = """
select n.nspname::text
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
where c.relname = 'qgis_projects'
  and c.relkind in ('r', 'p')
  and has_table_privilege(c.oid, 'select')
order by 1
"""


def uri_stockage(ds: QgsDataSourceUri, schema: str, nom: str | None = None) -> str:
    """URI de stockage PostgreSQL de QGIS (postgresql:?service=...&schema=...&project=...)."""
    url, requete = QUrl(), QUrlQuery()
    url.setScheme("postgresql")
    url.setHost(ds.host())
    if ds.port():
        url.setPort(int(ds.port()))
    if ds.username():
        url.setUserName(ds.username())
    if ds.password():
        url.setPassword(ds.password())
    if ds.service():
        requete.addQueryItem("service", ds.service())
    if ds.authConfigId():
        requete.addQueryItem("authcfg", ds.authConfigId())
    if ds.sslMode() != QgsDataSourceUri.SslPrefer:
        requete.addQueryItem("sslmode", QgsDataSourceUri.encodeSslMode(ds.sslMode()))
    requete.addQueryItem("dbname", ds.database())
    requete.addQueryItem("schema", schema)
    if nom:
        requete.addQueryItem("project", nom)
    url.setQuery(requete)
    # Forme encodee, comme QGIS : un nom avec %, # ou espace se relit a l'identique.
    return bytes(url.toEncoded()).decode("utf-8")


def projets_en_base(conninfo: str) -> list[tuple[str, str]]:
    """(URI de stockage, etiquette pg:<schema>/<nom>) des projets de toutes les tables qgis_projects."""
    ds = QgsDataSourceUri(conninfo)
    connexion = QgsProviderRegistry.instance().providerMetadata("postgres").createConnection(ds.uri(False), {})
    stockage = QgsApplication.projectStorageRegistry().projectStorageFromType("postgresql")
    projets = []
    for (schema,) in connexion.executeSql(REQUETE_SCHEMAS_PROJETS):
        for nom in sorted(stockage.listProjects(uri_stockage(ds, schema))):
            projets.append((uri_stockage(ds, schema, nom), f"pg:{schema}/{nom}"))
    return projets


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("racine", type=Path, nargs="?", help="Dossier racine des projets QGIS")
    parser.add_argument("--liste", type=Path, help="Fichier texte listant les projets, un chemin par ligne")
    parser.add_argument("--base", metavar="CONNEXION",
                        help='Controler aussi les projets stockes dans cette base (ex: "service=sig")')
    parser.add_argument("--service", dest="services", action="append", default=[], metavar="NOM")
    parser.add_argument("--dbname", dest="dbnames", action="append", default=[], metavar="NOM")
    parser.add_argument("--log", type=Path, default=Path("controle_projets.csv"))
    args = parser.parse_args()
    if args.racine and args.liste:
        sys.exit("Indiquer soit un dossier racine, soit --liste, pas les deux.")
    if not (args.racine or args.liste or args.base):
        sys.exit("Indiquer un dossier racine, --liste ou --base.")

    app = QgsApplication([], False)
    app.initQgis()
    rows: list[dict] = []
    try:
        projets = []
        if args.racine or args.liste:
            for path in collecter_projets(args.racine, args.liste):
                if path.exists():
                    projets.append((str(path), str(path)))
                else:
                    rows.append({"chemin_projet": str(path), "id_couche": "", "nom_couche": "",
                                 "statut": "projet_introuvable", "detail": ""})
        if args.base:
            projets += projets_en_base(args.base)
        for source, etiquette in projets:
            nb = controler_projet(source, etiquette, set(args.services), set(args.dbnames), rows)
            print(f"  [!] {etiquette} : {nb} point(s) a voir" if nb else f"  [x] {etiquette}")
    finally:
        app.exitQgis()

    with args.log.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    par_statut: dict[str, int] = {}
    for row in rows:
        par_statut[row["statut"]] = par_statut.get(row["statut"], 0) + 1
    print(f"\n{len(projets)} projet(s) controle(s). Journal : {args.log}")
    if par_statut:
        print("Points a voir :")
        for statut, n in sorted(par_statut.items(), key=lambda kv: -kv[1]):
            print(f"  {statut} : {n}")
    else:
        print("Rien a signaler.")
    sys.exit(1 if rows else 0)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Repointage de projets QGIS apres reorganisation d'une base PostgreSQL.

Lit les tables de correspondance (docs/format-correspondance.md) dans la base,
puis reecrit les couches PostgreSQL des projets .qgs/.qgz, et avec --base des
projets stockes en base (tables qgis_projects) :

- source de la couche : schema, table, cle (key=), colonne geometrique,
  type de geometrie (type=), SRID (srid=), filtre (sql=). Une couche sans
  cle primaire (key='tid') prend la cle primaire de la cible si elle en a une ;
- noms de champs de la couche : configuration des champs, alias, valeurs par
  defaut, contraintes, table attributaire, formulaire, style, etiquettes,
  proprietes definies par les donnees, champs virtuels, infobulles, actions ;
- references entre couches : jointures, relations, widgets "Relation de
  valeur", source enregistree dans l'arbre des couches ;
- mises en page : atlas (couche, nom de page, nom de fichier, tri, filtre),
  textes et proprietes evaluees pour l'entite de l'atlas, tables attributaires.

Avec --base, les styles des tables layer_styles suivent aussi leur table :
schema, table, colonne geometrique, noms de champs du QML et du SLD.

La cible de chaque couche depend du profil du projet (table projet_profil).
Motif d'un projet stocke en base : pg:<schema>/<nom>.

Signale sans modifier, dans le journal :
- les couches et les styles des relations a l'action "signaler" ;
- les champs absents de la cible encore utilises ;
- les noms de champs ecrits sans guillemets dans une expression, remplaces
  mais a verifier ;
- les mises en page qui citent encore un ancien nom de champ entre guillemets ;
- les filtres de widgets "Relation de valeur" qui utilisent current_parent_value().

Seules les couches de la base visee sont traitees : --service et/ou --dbname
(au moins un des deux, repetables).

Usage :
    python repoint_qgis.py <racine> --conn "service=sig" --service sig [--schema reorga_cfg]
        [--base] [--lot LOT] [--apply] [--backup-dir DOSSIER] [--log FICHIER]
    python repoint_qgis.py --liste panel.txt --conn "service=sig" --service sig --backup-dir DOSSIER [--apply]
    python repoint_qgis.py --base --conn "service=sig" --service sig [--schema-projets qgis] [--apply]

Le mode par defaut est une simulation : rien n'est ecrit.

Sauvegardes : fichiers dans <racine>/_backup_repointage/<horodatage> (ou
--backup-dir) ; projets en base dans <schema>.qgis_projects_bak, styles dans
<schema>.layer_styles_bak, avec le lot de l'execution. Retour arriere des styles :
    update <schema>.layer_styles s
    set f_table_schema = b.f_table_schema, f_table_name = b.f_table_name,
        f_geometry_column = b.f_geometry_column, styleqml = b.styleqml, stylesld = b.stylesld
    from <schema>.layer_styles_bak b
    where b.id = s.id and b.lot = '<lot>';
(sans colonne stylesld dans la table : retirer ", stylesld = b.stylesld")
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fnmatch
import io
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from convert_qgis_pgservice import TOKEN_RE, etree, get_param, mask_password, nom_sauvegarde, write_atomic

PG_PROVIDERS = {"postgres", "postgresraster"}
ITEM_TABLE_ATTRIBUTAIRE = "65649"  # types d'elements de mise en page QGIS
ITEM_HTML = "65651"
BACKUP_PREFIX = "_backup_"
BACKUP_DIRNAME = "_backup_repointage"
SCHEMA_DEFAUT = "reorga_cfg"

LOG_FIELDS = [
    "chemin_projet",
    "profil",
    "id_couche",
    "nom_couche",
    "statut",
    "ancienne_relation",
    "nouvelle_relation",
    "detail",
    "source_avant",
    "source_apres",
]

Signaler = Callable[[str, str], None]


# --------------------------------------------------------------------------
# Correspondance
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Cible:
    schema: str
    table: str
    cle: str | None = None
    type_geom: str | None = None
    srid: int | None = None


@dataclass
class Relation:
    ancien_schema: str
    ancienne_table: str
    nouveau_schema: str | None
    nouvelle_table: str | None
    action: str = "repointer"
    lot: str | None = None
    cibles: dict[str | None, Cible] = field(default_factory=dict)
    colonnes: dict[str | None, dict[str, str | None]] = field(default_factory=dict)

    def resoudre(self, profil: str | None) -> tuple[Cible, dict[str, str | None]]:
        """Cible et renommages de colonnes pour un profil de projet."""
        cible = (self.cibles.get(profil) if profil else None) or self.cibles.get(None)
        if cible is None:
            cible = Cible(self.nouveau_schema, self.nouvelle_table)
        colonnes = dict(self.colonnes.get(None, {}))
        if profil:
            colonnes.update(self.colonnes.get(profil, {}))
        return cible, colonnes


class Correspondance:
    def __init__(self, relations: list[Relation], regles: list[tuple[str, str]]):
        self.relations = {(r.ancien_schema, r.ancienne_table): r for r in relations}
        self.regles = regles  # (motif, profil), dans l'ordre d'examen

    def relation(self, schema: str, table: str) -> Relation | None:
        return self.relations.get((schema, table))

    def profil_projet(self, chemin: str) -> str | None:
        """Profil de la premiere regle dont le motif correspond au chemin."""
        chemin_norm = chemin.replace("\\", "/").lower()
        for motif, profil in self.regles:
            if fnmatch.fnmatchcase(chemin_norm, motif.replace("\\", "/").lower()):
                return profil
        return None

    @classmethod
    def depuis_lignes(cls, relations, cibles, colonnes, regles, lots=None) -> "Correspondance":
        """Construit la correspondance a partir des lignes des tables (dictionnaires)."""
        par_id: dict[int, Relation] = {}
        for r in relations:
            if lots and r["lot"] not in lots:
                continue
            par_id[r["id"]] = Relation(
                ancien_schema=r["ancien_schema"],
                ancienne_table=r["ancienne_table"],
                nouveau_schema=r["nouveau_schema"],
                nouvelle_table=r["nouvelle_table"],
                action=r["action"] or "repointer",
                lot=r["lot"],
            )
        for c in cibles:
            rel = par_id.get(c["relation_id"])
            if rel is not None:
                rel.cibles[c["profil"]] = Cible(
                    c["nouveau_schema"], c["nouvelle_table"], c["cle"], c["type_geom"], c["srid"]
                )
        for k in colonnes:
            rel = par_id.get(k["relation_id"])
            if rel is not None:
                rel.colonnes.setdefault(k["profil"], {})[k["ancienne_colonne"]] = k["nouvelle_colonne"]
        regles_triees = [(g["motif"], g["profil"]) for g in sorted(regles, key=lambda g: g["ordre"])]
        return cls(list(par_id.values()), regles_triees)

    def controler(self) -> list[str]:
        """Controles que les contraintes de la base ne couvrent pas."""
        erreurs = []
        for rel in self.relations.values():
            nom = f"{rel.ancien_schema}.{rel.ancienne_table}"
            if rel.action == "signaler" and (rel.cibles or rel.colonnes):
                erreurs.append(f"{nom} : relation a signaler avec des cibles ou des colonnes")
            if rel.action == "repointer" and not (rel.nouveau_schema and rel.nouvelle_table):
                erreurs.append(f"{nom} : relation a repointer sans destination")
            for profil in set(rel.colonnes) | {None}:
                _, colonnes = rel.resoudre(profil)
                nouveaux = [n for n in colonnes.values() if n]
                doublons = sorted({n for n in nouveaux if nouveaux.count(n) > 1})
                if doublons:
                    erreurs.append(
                        f"{nom} (profil {profil or 'par defaut'}) : plusieurs colonnes renommees en {', '.join(doublons)}"
                    )
        return erreurs


def charger_correspondance(conn, schema: str, lots=None) -> Correspondance:
    """Lit les tables de correspondance du schema indique."""
    def lignes(requete: str) -> list[dict]:
        with conn.cursor() as cur:
            cur.execute(requete.format(s=schema_sql))
            noms = [d[0] for d in cur.description]
            return [dict(zip(noms, ligne)) for ligne in cur.fetchall()]

    schema_sql = '"' + schema.replace('"', '""') + '"'
    relations = lignes(
        "select id, lot, ancien_schema, ancienne_table, nouveau_schema, nouvelle_table, action from {s}.relation"
    )
    cibles = lignes(
        "select c.relation_id, p.nom as profil, c.nouveau_schema, c.nouvelle_table, c.cle, c.type_geom, c.srid"
        " from {s}.cible c left join {s}.profil p on p.id = c.profil_id"
    )
    colonnes = lignes(
        "select k.relation_id, p.nom as profil, k.ancienne_colonne, k.nouvelle_colonne"
        " from {s}.colonne k left join {s}.profil p on p.id = k.profil_id"
    )
    regles = lignes(
        "select g.ordre, g.motif, p.nom as profil from {s}.projet_profil g join {s}.profil p on p.id = g.profil_id"
    )
    return Correspondance.depuis_lignes(relations, cibles, colonnes, regles, lots)


# --------------------------------------------------------------------------
# Source d'une couche PostgreSQL
# --------------------------------------------------------------------------

TABLE_RE = re.compile(
    r'table="(?P<schema>(?:[^"]|"")*)"\."(?P<table>(?:[^"]|"")*)"(?:[ ]+\((?P<geom>[^)]*)\))?'
)
IDENT_NU_RE = re.compile(r"^[a-z_][a-z0-9_$]*$")


def quote_ident(nom: str) -> str:
    return '"' + nom.replace('"', '""') + '"'


@dataclass
class SourcePg:
    avant_table: str
    schema: str
    table: str
    geom: str | None
    apres_table: str
    sql: str | None

    @classmethod
    def lire(cls, datasource: str) -> "SourcePg | None":
        m = TABLE_RE.search(datasource)
        if not m:
            return None
        pos_sql = datasource.find("sql=", m.end())
        apres, sql = (datasource[m.end():], None) if pos_sql == -1 else (datasource[m.end():pos_sql], datasource[pos_sql + 4:])
        return cls(
            avant_table=datasource[: m.start()],
            schema=m.group("schema").replace('""', '"'),
            table=m.group("table").replace('""', '"'),
            geom=m.group("geom"),
            apres_table=apres,
            sql=sql,
        )

    def ecrire(self) -> str:
        table = f"table={quote_ident(self.schema)}.{quote_ident(self.table)}"
        if self.geom:
            table += f" ({self.geom})"
        sql = "" if self.sql is None else "sql=" + self.sql
        return self.avant_table + table + self.apres_table + sql

    def param(self, cle: str) -> str | None:
        return get_param(self.avant_table, cle) or get_param(self.apres_table, cle)

    def poser_param(self, cle: str, valeur: str) -> None:
        """Remplace la valeur d'un parametre, ou l'ajoute avant table=."""
        for attr in ("avant_table", "apres_table"):
            texte = getattr(self, attr)
            for m in TOKEN_RE.finditer(texte):
                if m.group("key") == cle:
                    setattr(self, attr, texte[: m.start("val")] + valeur + texte[m.end("val"):])
                    return
        if self.avant_table and not self.avant_table.endswith(" "):
            self.avant_table += " "
        self.avant_table += f"{cle}={valeur} "


def lire_cle(valeur: str | None) -> list[str]:
    """key='gid' ou key='"a","b"' : liste des colonnes de la cle."""
    if not valeur:
        return []
    if '"' in valeur:
        return [n.replace('""', '"') for n in re.findall(r'"((?:[^"]|"")*)"', valeur)]
    return [n.strip() for n in valeur.split(",") if n.strip()]


def ecrire_cle(colonnes: list[str]) -> str:
    if len(colonnes) == 1:
        texte = colonnes[0]
    else:
        texte = ",".join(quote_ident(c) for c in colonnes)
    return "'" + texte.replace("\\", "\\\\").replace("'", "\\'") + "'"


# --------------------------------------------------------------------------
# Renommage dans le SQL (filtre sql=) et dans les expressions QGIS
# --------------------------------------------------------------------------

MOTS_EXPRESSION = {
    "and", "or", "not", "in", "like", "ilike", "is", "null", "true", "false",
    "case", "when", "then", "else", "end", "between", "similar", "to", "escape",
}
JETON_RE = re.compile(
    r"(?P<chaine>'(?:[^'\\]|''|\\.)*')"
    r'|(?P<guillemets>"(?:[^"]|"")*")'
    r"|(?P<nu>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<autre>.)",
    re.S,
)


def _renommer(texte: str, colonnes: dict[str, str | None], signaler: Signaler, ou: str, sql_pg: bool) -> str:
    """Renomme les noms de champs d'une expression (sql_pg=False) ou d'un filtre
    PostgreSQL (sql_pg=True). Les chaines entre apostrophes ne sont pas touchees.
    En PostgreSQL, un nom sans guillemets est mis en minuscules avant comparaison."""
    morceaux = []
    jetons = list(JETON_RE.finditer(texte))
    for i, m in enumerate(jetons):
        brut = m.group(0)
        if m.group("guillemets"):
            nom = brut[1:-1].replace('""', '"')
            if nom in colonnes:
                nouveau = colonnes[nom]
                if nouveau is None:
                    signaler("champ_absent", f"{ou} : {nom}")
                else:
                    brut = quote_ident(nouveau)
        elif m.group("nu"):
            nom = brut.lower() if sql_pg else brut
            precedent = jetons[i - 1].group(0) if i > 0 else ""
            suivant = next((j.group(0) for j in jetons[i + 1:] if not j.group(0).isspace()), "")
            appel = suivant == "("
            variable = precedent in ("@", "$")  # @variable, $id, $area...
            if nom in colonnes and not appel and not variable and brut.lower() not in MOTS_EXPRESSION:
                nouveau = colonnes[nom]
                if nouveau is None:
                    signaler("champ_absent", f"{ou} : {nom}")
                else:
                    brut = nouveau if IDENT_NU_RE.match(nouveau) else quote_ident(nouveau)
                    if not sql_pg:
                        signaler("nom_nu_remplace", f"{ou} : {nom} -> {nouveau}")
        morceaux.append(brut)
    return "".join(morceaux)


def renommer_expression(expr, colonnes, signaler, ou) -> str:
    return _renommer(expr, colonnes, signaler, ou, sql_pg=False)


def renommer_sql(sql, colonnes, signaler, ou) -> str:
    return _renommer(sql, colonnes, signaler, ou, sql_pg=True)


GABARIT_RE = re.compile(r"\[%(.*?)%\]", re.S)


def renommer_gabarit(texte, colonnes, signaler, ou) -> str:
    """Infobulles et actions : seules les expressions entre [% et %] sont lues."""
    return GABARIT_RE.sub(lambda m: "[%" + renommer_expression(m.group(1), colonnes, signaler, ou) + "%]", texte)


CURRENT_VALUE_RE = re.compile(r"(\bcurrent_value\s*\(\s*')((?:[^'\\]|''|\\.)*)('\s*\))")


def renommer_current_value(expr, colonnes, signaler, ou) -> str:
    """current_value('champ') : le nom de champ est une chaine, pas un identifiant."""
    def remplacer(m):
        nom = m.group(2).replace("''", "'")
        nouveau = renommer_nom(nom, colonnes, signaler, ou)
        return m.group(1) + nouveau.replace("'", "''") + m.group(3) if nouveau != nom else m.group(0)
    return CURRENT_VALUE_RE.sub(remplacer, expr)


def renommer_nom(nom, colonnes, signaler, ou) -> str:
    """Nom de champ brut (pas une expression)."""
    if nom in colonnes:
        if colonnes[nom] is None:
            signaler("champ_absent", f"{ou} : {nom}")
            return nom
        return colonnes[nom]
    return nom


def renommer_nom_ou_expression(valeur, colonnes, signaler, ou) -> str:
    """Valeur qui est un nom de champ si elle en est un, sinon une expression."""
    if valeur in colonnes:
        return renommer_nom(valeur, colonnes, signaler, ou)
    return renommer_expression(valeur, colonnes, signaler, ou)


# --------------------------------------------------------------------------
# Champs d'une couche dans le projet
# --------------------------------------------------------------------------

# (chemin XPath relatif a <maplayer>, attribut contenant un nom de champ brut)
# Reglages que QGIS ecrit pour chaque champ : une colonne absente n'y est pas
# signalee, QGIS ignore ces reglages a l'ouverture.
CONFIG_PAR_CHAMP = [
    (".//fieldConfiguration/field", "name"),
    (".//aliases/alias", "field"),
    (".//defaults/default", "field"),
    (".//constraints/constraint", "field"),
    (".//constraintExpressions/constraint", "field"),
    (".//splitPolicies/policy", "field"),
    (".//duplicatePolicies/policy", "field"),
    (".//mergePolicies/policy", "field"),
    (".//attributetableconfig/columns/column[@type='field']", "name"),
    (".//editable/field", "name"),
    (".//labelOnTop/field", "name"),
    (".//reuseLastValue/field", "name"),
]
# Usages d'un champ : une colonne absente y est signalee.
NOMS_BRUTS = [
    (".//attributeEditorField", "name"),
    (".//vectorjoins/join", "targetFieldName"),
    (".//Option[@name='field']", "value"),
    (".//*[@classificationField]", "classificationField"),
]
TEXTES_BRUTS = [".//excludeAttributesWMS/attribute", ".//excludeAttributesWFS/attribute"]
# (chemin, attribut contenant une expression)
EXPRESSIONS = [
    (".//rule", "filter"),
    (".//Option[@name='expression']", "value"),
    (".//defaults/default", "expression"),
    (".//constraintExpressions/constraint", "exp"),
    (".//expressionfields/field", "expression"),
    (".//conditionalstyles//style", "rule"),
    (".//DiagramCategory/attribute", "field"),
    (".//*[@classificationAttributeExpression]", "classificationAttributeExpression"),
]
TEXTES_EXPRESSIONS = ["./previewExpression"]
# Options d'un widget "Relation de valeur" qui designent des champs de la couche liee.
VALUE_RELATION_NOMS = ("Key", "Value", "Group", "OrderByFieldName")
VALUE_RELATION_EXPRESSIONS = ("Description", "FilterExpression")
GABARITS = [(".//actionsetting", "action")]
TEXTES_GABARITS = ["./mapTip"]


def renommer_champs_couche(maplayer, colonnes: dict[str, str | None], signaler: Signaler) -> None:
    if not colonnes:
        return
    for chemin, attr in CONFIG_PAR_CHAMP:
        for el in maplayer.iterfind(chemin):
            if el.get(attr) is not None:
                el.set(attr, renommer_nom(el.get(attr), colonnes, lambda *_: None, ""))
    for chemin, attr in NOMS_BRUTS:
        for el in maplayer.iterfind(chemin):
            if el.get(attr) is not None:
                el.set(attr, renommer_nom(el.get(attr), colonnes, signaler, f"{el.tag}@{attr}"))
    for chemin in TEXTES_BRUTS:
        for el in maplayer.iterfind(chemin):
            if el.text:
                el.text = renommer_nom(el.text, colonnes, signaler, el.tag)
    for chemin, attr in EXPRESSIONS:
        for el in maplayer.iterfind(chemin):
            if el.get(attr):
                el.set(attr, renommer_expression(el.get(attr), colonnes, signaler, f"{el.tag}@{attr}"))
    for chemin in TEXTES_EXPRESSIONS:
        for el in maplayer.iterfind(chemin):
            if el.text:
                el.text = renommer_expression(el.text, colonnes, signaler, el.tag)
    for chemin, attr in GABARITS:
        for el in maplayer.iterfind(chemin):
            if el.get(attr):
                el.set(attr, renommer_gabarit(el.get(attr), colonnes, signaler, f"{el.tag}@{attr}"))
    for chemin in TEXTES_GABARITS:
        for el in maplayer.iterfind(chemin):
            if el.text:
                el.text = renommer_gabarit(el.text, colonnes, signaler, el.tag)

    # Style : attr est un nom de champ s'il en est un, sinon une expression.
    for el in maplayer.iterfind(".//renderer-v2"):
        if el.get("attr"):
            el.set("attr", renommer_nom_ou_expression(el.get("attr"), colonnes, signaler, "renderer-v2@attr"))
    # Etiquettes : fieldName est un nom de champ ou une expression selon isExpression.
    for el in maplayer.iterfind(".//text-style"):
        valeur = el.get("fieldName")
        if valeur:
            if el.get("isExpression") == "1":
                el.set("fieldName", renommer_expression(valeur, colonnes, signaler, "text-style@fieldName"))
            else:
                el.set("fieldName", renommer_nom(valeur, colonnes, signaler, "text-style@fieldName"))


# --------------------------------------------------------------------------
# Projet
# --------------------------------------------------------------------------

@dataclass
class CoucheRepointee:
    colonnes: dict[str, str | None]
    source: str


class Projet:
    """Repointage d'un document projet QGIS (XML)."""

    def __init__(self, corresp: Correspondance, services: set[str], dbnames: set[str],
                 cles_primaires: dict[tuple[str, str], list[str]] | None = None):
        self.corresp = corresp
        self.services = services
        self.dbnames = dbnames
        # (schema, table) -> colonnes de la cle primaire, lues dans la base
        self.cles_primaires = cles_primaires or {}

    def base_visee(self, source: SourcePg) -> bool:
        return (self.services and source.param("service") in self.services) or (
            self.dbnames and source.param("dbname") in self.dbnames
        )

    def traiter(self, xml_bytes: bytes, chemin: str, chemin_log: str, rows: list[dict]) -> tuple[bytes | None, int]:
        parser = etree.XMLParser(remove_comments=False, remove_pis=False, strip_cdata=False)
        tree = etree.fromstring(xml_bytes, parser=parser).getroottree()
        root = tree.getroot()
        profil = self.corresp.profil_projet(chemin)
        avant = etree.tostring(root)

        def ligne(statut, id_couche="", nom_couche="", ancienne="", nouvelle="", detail="", src_avant="", src_apres=""):
            rows.append({
                "chemin_projet": chemin_log, "profil": profil or "", "id_couche": id_couche,
                "nom_couche": nom_couche, "statut": statut, "ancienne_relation": ancienne,
                "nouvelle_relation": nouvelle, "detail": detail,
                "source_avant": mask_password(src_avant), "source_apres": mask_password(src_apres),
            })

        repointees: dict[str, CoucheRepointee] = {}
        noms: dict[str, str] = {}
        nb_couches = 0

        for maplayer in root.iter("maplayer"):
            provider_el = maplayer.find("provider")
            ds_el = maplayer.find("datasource")
            if provider_el is None or (provider_el.text or "") not in PG_PROVIDERS:
                continue
            if ds_el is None or not (ds_el.text or "").strip():
                continue
            id_couche = maplayer.findtext("id") or ""
            nom_couche = maplayer.findtext("layername") or ""
            noms[id_couche] = nom_couche
            source = SourcePg.lire(ds_el.text)
            if source is None:
                if get_param(ds_el.text, "service") in self.services or get_param(ds_el.text, "dbname") in self.dbnames:
                    ligne("source_non_reconnue", id_couche, nom_couche, src_avant=ds_el.text,
                          detail="table= illisible (requete SQL ?) : a traiter a la main")
                continue
            if not self.base_visee(source):
                continue
            relation = self.corresp.relation(source.schema, source.table)
            if relation is None:
                continue
            ancienne = f"{source.schema}.{source.table}"
            if relation.action == "signaler":
                ligne("signalee", id_couche, nom_couche, ancienne, src_avant=ds_el.text,
                      detail="relation supprimee ou archivee")
                continue

            cible, colonnes = relation.resoudre(profil)

            def signaler(statut, detail, _id=id_couche, _nom=nom_couche, _anc=ancienne):
                ligne(statut, _id, _nom, _anc, detail=detail)

            ds_avant = ds_el.text
            cle_primaire = self.cles_primaires.get((cible.schema, cible.table))
            nouvelle_source = self.repointer_source(source, cible, colonnes, signaler, cle_primaire)
            ds_el.text = nouvelle_source
            repointees[id_couche] = CoucheRepointee(colonnes, nouvelle_source)
            statut = "repointee" if nouvelle_source != ds_avant else "source_inchangee"
            ligne(statut, id_couche, nom_couche, ancienne, f"{cible.schema}.{cible.table}",
                  src_avant=ds_avant, src_apres=nouvelle_source)
            renommer_champs_couche(maplayer, colonnes, signaler)
            nb_couches += 1

        if repointees:
            self.references_entre_couches(root, repointees, noms, ligne)
            self.mises_en_page(root, repointees, noms, ligne)

        if etree.tostring(root) == avant:
            return None, 0
        return etree.tostring(tree, xml_declaration=True, encoding="UTF-8", standalone=False), nb_couches

    @staticmethod
    def repointer_source(source: SourcePg, cible: Cible, colonnes, signaler: Signaler,
                         cle_primaire: list[str] | None = None) -> str:
        """cle_primaire : colonnes de la cle primaire de la cible, si elle en a une.
        Une couche sans cle primaire a la cle tid (identifiant physique de la ligne),
        qui ne marche pas a travers une vue : elle prend la cle primaire de la cible."""
        source.schema, source.table = cible.schema, cible.table
        if source.geom:
            source.geom = renommer_nom(source.geom, colonnes, signaler, "colonne geometrique")
        cle = lire_cle(source.param("key"))
        if cible.cle:
            source.poser_param("key", ecrire_cle(lire_cle(cible.cle)))
        elif cle == ["tid"] and cle_primaire:
            source.poser_param("key", ecrire_cle(cle_primaire))
            signaler("cle_tid_remplacee", f"cle tid remplacee par la cle primaire {', '.join(cle_primaire)}")
        else:
            if cle:
                nouvelle = [renommer_nom(c, colonnes, signaler, "cle") for c in cle]
                if nouvelle != cle:
                    source.poser_param("key", ecrire_cle(nouvelle))
        if cible.type_geom:
            source.poser_param("type", cible.type_geom)
        if cible.srid:
            source.poser_param("srid", str(cible.srid))
        if source.sql:
            source.sql = renommer_sql(source.sql, colonnes, signaler, "filtre sql=")
        return source.ecrire()

    @staticmethod
    def references_entre_couches(root, repointees: dict[str, CoucheRepointee], noms, ligne) -> None:
        def colonnes_de(id_couche):
            couche = repointees.get(id_couche)
            return couche.colonnes if couche else {}

        def signaleur(id_couche):
            return lambda statut, detail: ligne(statut, id_couche, noms.get(id_couche, ""), detail=detail)

        # Jointures : joinFieldName et les champs retenus sont ceux de la couche jointe.
        for join in root.iterfind(".//vectorjoins/join"):
            id_jointe = join.get("joinLayerId")
            colonnes = colonnes_de(id_jointe)
            if colonnes:
                signaler = signaleur(id_jointe)
                if join.get("joinFieldName"):
                    join.set("joinFieldName", renommer_nom(join.get("joinFieldName"), colonnes, signaler, "jointure@joinFieldName"))
                for f in join.iterfind(".//field"):
                    if f.get("name"):
                        f.set("name", renommer_nom(f.get("name"), colonnes, signaler, "jointure/field@name"))
                # Champs joints dans la couche qui porte la jointure : <prefixe><champ>.
                # Sans prefixe personnalise, QGIS prend le nom de la couche jointe suivi de _.
                if join.get("hasCustomPrefix") == "1":
                    prefixe = join.get("customPrefix") or ""
                else:
                    prefixe = noms.get(id_jointe, "") + "_"
                joints = {prefixe + a: (prefixe + n if n is not None else None) for a, n in colonnes.items()}
                porteuse = next(join.iterancestors("maplayer"), None)
                if porteuse is not None:
                    id_porteuse = porteuse.findtext("id") or ""
                    renommer_champs_couche(porteuse, joints, signaleur(id_porteuse))

        # Relations du projet, et copies enregistrees dans chaque couche (relations faibles) :
        # sous <referencedLayers>, la couche porteuse est la fille et layerId la mere ;
        # sous <referencingLayers>, l'inverse.
        for rel in root.iter("relation"):
            id_fille, id_mere = rel.get("referencingLayer"), rel.get("referencedLayer")
            parent = rel.getparent()
            if id_fille is None and id_mere is None and parent is not None:
                porteuse = next(rel.iterancestors("maplayer"), None)
                id_porteuse = porteuse.findtext("id") if porteuse is not None else None
                if parent.tag == "referencedLayers":
                    id_fille, id_mere = id_porteuse, rel.get("layerId")
                elif parent.tag == "referencingLayers":
                    id_fille, id_mere = rel.get("layerId"), id_porteuse
            for ref in rel.iterfind("fieldRef"):
                if ref.get("referencingField") and colonnes_de(id_fille):
                    ref.set("referencingField", renommer_nom(ref.get("referencingField"), colonnes_de(id_fille),
                                                             signaleur(id_fille), "relation@referencingField"))
                if ref.get("referencedField") and colonnes_de(id_mere):
                    ref.set("referencedField", renommer_nom(ref.get("referencedField"), colonnes_de(id_mere),
                                                            signaleur(id_mere), "relation@referencedField"))
            id_autre = rel.get("layerId")
            if id_autre in repointees and rel.get("dataSource"):
                rel.set("dataSource", repointees[id_autre].source)

        # Widgets "Relation de valeur" : les options designent des champs de la couche liee,
        # sauf current_value('champ') dans le filtre, qui designe un champ du formulaire.
        for widget in root.iterfind(".//editWidget[@type='ValueRelation']"):
            options = {o.get("name"): o for o in widget.iter("Option") if o.get("name")}
            id_liee = options["Layer"].get("value") if "Layer" in options else None
            porteuse = next(widget.iterancestors("maplayer"), None)
            id_form = porteuse.findtext("id") if porteuse is not None else None
            if id_liee in repointees:
                colonnes, signaler = colonnes_de(id_liee), signaleur(id_liee)
                for nom_option in VALUE_RELATION_NOMS:
                    opt = options.get(nom_option)
                    if opt is not None and opt.get("value"):
                        opt.set("value", renommer_nom(opt.get("value"), colonnes, signaler, f"ValueRelation@{nom_option}"))
                for nom_option in VALUE_RELATION_EXPRESSIONS:
                    opt = options.get(nom_option)
                    if opt is not None and opt.get("value"):
                        opt.set("value", renommer_expression(opt.get("value"), colonnes, signaler, f"ValueRelation@{nom_option}"))
                if "LayerSource" in options:
                    options["LayerSource"].set("value", repointees[id_liee].source)
            filtre = options.get("FilterExpression")
            if filtre is not None and filtre.get("value"):
                if colonnes_de(id_form):
                    filtre.set("value", renommer_current_value(filtre.get("value"), colonnes_de(id_form),
                                                               signaleur(id_form), "ValueRelation@FilterExpression"))
                if "current_parent_value" in filtre.get("value") and (id_liee in repointees or id_form in repointees):
                    ligne("a_verifier", id_form or "", noms.get(id_form, ""),
                          detail="current_parent_value dans le filtre d'un widget Relation de valeur : a relire")

        # Arbre des couches : copie de la source.
        for noeud in root.iter("layer-tree-layer"):
            if noeud.get("id") in repointees and noeud.get("source"):
                noeud.set("source", repointees[noeud.get("id")].source)

    @staticmethod
    def mises_en_page(root, repointees: dict[str, CoucheRepointee], noms, ligne) -> None:
        """Mises en page : ce qui depend de la couche de l'atlas (nom de page,
        nom de fichier, tri, filtre, textes et proprietes evaluees pour
        l'entite courante) et les tables attributaires. Un ancien nom de champ
        encore cite entre guillemets apres reecriture est signale."""
        relations = {r.get("id"): r.get("referencingLayer") for r in root.iterfind("./relations/relation")}
        for layout in root.iter("Layout"):
            nom_mep = layout.get("name", "")

            def signaleur(id_couche):
                return lambda statut, detail: ligne(statut, id_couche, noms.get(id_couche, ""),
                                                    detail=f"mise en page {nom_mep} : {detail}")

            atlas = layout.find("Atlas")
            id_atlas = atlas.get("coverageLayer") if atlas is not None else None
            if id_atlas in repointees:
                colonnes, signaler = repointees[id_atlas].colonnes, signaleur(id_atlas)
                if atlas.get("coverageLayerSource"):
                    atlas.set("coverageLayerSource", repointees[id_atlas].source)
                if atlas.get("pageNameExpression"):
                    atlas.set("pageNameExpression", renommer_nom_ou_expression(
                        atlas.get("pageNameExpression"), colonnes, signaler, "atlas@pageNameExpression"))
                for attr in ("filenamePattern", "sortKey", "featureFilter"):
                    if atlas.get(attr):
                        atlas.set(attr, renommer_expression(atlas.get(attr), colonnes, signaler, f"atlas@{attr}"))
                for el in layout.iter():
                    if el.get("labelText"):
                        el.set("labelText", renommer_gabarit(el.get("labelText"), colonnes, signaler, "etiquette"))
                    if el.get("type") == ITEM_HTML and el.get("html") and el.get("evaluateExpressions") in ("true", "1"):
                        el.set("html", renommer_gabarit(el.get("html"), colonnes, signaler, "cadre HTML"))
                for opt in layout.iterfind(".//Option[@name='expression']"):
                    if opt.get("value"):
                        opt.set("value", renommer_expression(opt.get("value"), colonnes, signaler, "propriete definie par les donnees"))

            for table in layout.iter():
                if table.get("type") != ITEM_TABLE_ATTRIBUTAIRE:
                    continue
                if table.get("vectorLayer") in repointees and table.get("vectorLayerSource"):
                    table.set("vectorLayerSource", repointees[table.get("vectorLayer")].source)
                origine = table.get("source", "0")
                if origine == "1":  # entite courante de l'atlas
                    id_table = id_atlas
                elif origine == "2":  # entites filles d'une relation
                    id_table = relations.get(table.get("relationId"))
                else:
                    id_table = table.get("vectorLayer")
                if id_table not in repointees:
                    continue
                colonnes, signaler = repointees[id_table].colonnes, signaleur(id_table)
                for col in table.iter("column"):
                    if col.get("attribute"):
                        col.set("attribute", renommer_nom_ou_expression(col.get("attribute"), colonnes, signaler,
                                                                        "table attributaire"))
                if table.get("featureFilter"):
                    table.set("featureFilter", renommer_expression(table.get("featureFilter"), colonnes, signaler,
                                                                   "filtre de table attributaire"))

            textes = [v for el in layout.iter() for v in el.attrib.values()]
            textes += [el.text for el in layout.iter() if el.text]
            texte = "\n".join(textes)
            for id_couche, couche in repointees.items():
                if id_couche not in texte:
                    continue
                restants = sorted(a for a, n in couche.colonnes.items() if n != a and f'"{a}"' in texte)
                if restants:
                    ligne("mise_en_page_a_verifier", id_couche, noms.get(id_couche, ""),
                          detail=f"mise en page {nom_mep} : anciens noms de champs encore cites {', '.join(restants)}")


# --------------------------------------------------------------------------
# Fichiers
# --------------------------------------------------------------------------

def traiter_fichier(path: Path, projet: Projet, rows: list[dict]) -> tuple[bytes | None, int]:
    data = path.read_bytes()
    chemin = str(path.resolve())
    if path.suffix.lower() != ".qgz":
        return projet.traiter(data, chemin, str(path), rows)
    return traiter_qgz(data, projet, chemin, str(path), rows)


def traiter_qgz(data: bytes, projet: Projet, chemin: str, chemin_log: str, rows: list[dict]) -> tuple[bytes | None, int]:
    """Projet .qgz : le .qgs interne est reecrit, les autres fichiers (.qgd...) sont gardes tels quels."""
    with zipfile.ZipFile(io.BytesIO(data)) as zin:
        infos = zin.infolist()
        noms_qgs = [i.filename for i in infos if i.filename.lower().endswith(".qgs")]
        if not noms_qgs:
            return None, 0
        contenus = {i.filename: (i, zin.read(i.filename)) for i in infos}
    nom_qgs = noms_qgs[0]
    nouveau, nb = projet.traiter(contenus[nom_qgs][1], chemin, f"{chemin_log}!{nom_qgs}", rows)
    if nouveau is None:
        return None, 0
    contenus[nom_qgs] = (contenus[nom_qgs][0], nouveau)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zout:
        for info, contenu in contenus.values():
            nouvelle_info = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
            nouvelle_info.compress_type = info.compress_type
            nouvelle_info.external_attr = info.external_attr
            zout.writestr(nouvelle_info, contenu)
    return buffer.getvalue(), nb


def collecter_projets(racine: Path | None, liste: Path | None, backup_dir: Path | None) -> list[Path]:
    if liste is not None:
        chemins = []
        for ligne in liste.read_text(encoding="utf-8-sig").splitlines():
            ligne = ligne.strip()
            if not ligne or ligne.startswith("#"):
                continue
            p = Path(ligne)
            if not p.exists():
                print(f"  [!] introuvable, ignore : {p}", file=sys.stderr)
                continue
            chemins.append(p)
        return chemins
    # Les sauvegardes (_backup_* et tout le dossier --backup-dir) ne sont jamais
    # retraitees : elles contiennent les anciens noms et servent au retour arriere.
    exclu = backup_dir.resolve() if backup_dir is not None else None
    return sorted(
        p for p in list(racine.rglob("*.qgs")) + list(racine.rglob("*.qgz"))
        if not any(part.startswith(BACKUP_PREFIX) for part in p.relative_to(racine).parts)
        and (exclu is None or exclu not in p.resolve().parents)
    )


# --------------------------------------------------------------------------
# Base : cles primaires, projets stockes en base, styles enregistres en base
# --------------------------------------------------------------------------

TABLE_STYLES = "layer_styles"
TABLE_STYLES_BAK = "layer_styles_bak"
COLONNES_STYLES = ("id", "f_table_catalog", "f_table_schema", "f_table_name", "f_geometry_column", "styleqml")

REQUETE_CLES = """
select n.nspname::text, c.relname::text, array_agg(a.attname::text order by k.ordre)
from pg_index i
join pg_class c on c.oid = i.indrelid
join pg_namespace n on n.oid = c.relnamespace
cross join lateral unnest(i.indkey::int2[]) with ordinality as k(attnum, ordre)
join pg_attribute a on a.attrelid = c.oid and a.attnum = k.attnum
where i.indisprimary
group by n.nspname, c.relname
"""

# Tables (pas les vues : une vue de transition porte le meme nom que la table deplacee)
REQUETE_TABLES = """
select n.nspname::text
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
where c.relname = %s
  and c.relkind in ('r', 'p')
  and has_table_privilege(c.oid, 'select')
  and exists (select 1 from pg_attribute a where a.attrelid = c.oid and a.attname = %s and not a.attisdropped)
order by 1
"""


def lire_lignes(conn, requete, params=()) -> list[tuple]:
    with conn.cursor() as cur:
        cur.execute(requete, params)
        resultat = cur.fetchall()
    conn.rollback()
    return resultat


def charger_cles_primaires(conn) -> dict[tuple[str, str], list[str]]:
    return {(schema, table): list(colonnes) for schema, table, colonnes in lire_lignes(conn, REQUETE_CLES)}


def schemas_avec_table(conn, table: str, colonne: str) -> list[str]:
    """Schemas qui contiennent une table de ce nom, lisible, avec cette colonne."""
    return [r[0] for r in lire_lignes(conn, REQUETE_TABLES, (table, colonne))]


def ligne_journal(chemin, statut, detail="", id_couche="", nom_couche="", ancienne="", nouvelle="") -> dict:
    row = dict.fromkeys(LOG_FIELDS, "")
    row.update(chemin_projet=chemin, statut=statut, detail=detail, id_couche=id_couche,
               nom_couche=nom_couche, ancienne_relation=ancienne, nouvelle_relation=nouvelle)
    return row


def traiter_projets_base(conn, projet: Projet, schemas: list[str], apply: bool, lot: str,
                         rows: list[dict]) -> tuple[int, int, list[tuple[str, str]]]:
    """Projets des tables qgis_projects. Le motif de profil d'un projet est
    pg:<schema>/<nom>. Chaque projet est traite dans sa propre transaction,
    ligne verrouillee : la copie dans <schema>.qgis_projects_bak et la mise a
    jour passent ensemble ou pas du tout."""
    from convert_qgis_pgservice_db import (
        TABLE_PROJETS,
        TABLE_SAUVEGARDE,
        ZIP_SIGNATURE,
        creer_table_sauvegarde,
        lister_projets,
        psycopg,
        sql,
    )

    n_projets, n_modifies, echecs = 0, 0, []
    for schema in schemas:
        try:
            noms = lister_projets(conn, schema)
            if noms and apply:
                creer_table_sauvegarde(conn, schema)
        except psycopg.Error as exc:
            conn.rollback()
            motif = str(exc).strip()
            print(f"  [!] {schema}.{TABLE_PROJETS} : schema ignore ({motif})", file=sys.stderr)
            echecs.append((f"{schema}.{TABLE_PROJETS}", motif))
            continue
        projets = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(TABLE_PROJETS))
        sauvegarde = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(TABLE_SAUVEGARDE))
        for nom in noms:
            n_projets += 1
            etiquette = f"pg:{schema}/{nom}"
            try:
                with conn.cursor() as cur:
                    lecture = "select content from {} where name = %s" + (" for update" if apply else "")
                    cur.execute(sql.SQL(lecture).format(projets), (nom,))
                    ligne = cur.fetchone()
                    contenu = bytes(ligne[0]) if ligne and ligne[0] is not None else b""
                    if not contenu.startswith(ZIP_SIGNATURE):
                        conn.rollback()
                        if contenu:
                            rows.append(ligne_journal(etiquette, "contenu_non_qgz"))
                        continue
                    try:
                        nouveau, nb = traiter_qgz(contenu, projet, etiquette, etiquette, rows)
                    except (etree.XMLSyntaxError, zipfile.BadZipFile) as exc:
                        conn.rollback()
                        print(f"  [!] {etiquette} : illisible ({exc})", file=sys.stderr)
                        rows.append(ligne_journal(etiquette, "contenu_illisible", str(exc)))
                        continue
                    if nouveau is None:
                        conn.rollback()
                        continue
                    if not apply:
                        conn.rollback()
                        n_modifies += 1
                        print(f"  [ ] {etiquette} : {nb} couche(s) seraient repointees (simulation)")
                        continue
                    cur.execute(
                        sql.SQL("insert into {} (name, metadata, content, lot) "
                                "select name, metadata, content, %s from {} where name = %s").format(sauvegarde, projets),
                        (lot, nom),
                    )
                    cur.execute(sql.SQL("update {} set content = %s where name = %s").format(projets), (nouveau, nom))
                conn.commit()
                n_modifies += 1
                print(f"  [x] {etiquette} : {nb} couche(s) repointee(s)")
            except psycopg.Error as exc:
                conn.rollback()
                print(f"  [!] {etiquette} : ecriture impossible ({str(exc).strip()})", file=sys.stderr)
                echecs.append((etiquette, str(exc).strip()))
    return n_projets, n_modifies, echecs


def _arbre_xml(texte: str):
    parser = etree.XMLParser(remove_comments=False, remove_pis=False, strip_cdata=False)
    return etree.fromstring(texte.encode("utf-8"), parser=parser).getroottree()


def renommer_qml(texte: str | None, colonnes, signaler: Signaler) -> str | None:
    """Style QGIS (QML) : memes reglages par champ que dans un projet."""
    if not texte or not colonnes:
        return texte
    arbre = _arbre_xml(texte)
    avant = etree.tostring(arbre, encoding="unicode")
    renommer_champs_couche(arbre.getroot(), colonnes, signaler)
    apres = etree.tostring(arbre, encoding="unicode")
    return texte if apres == avant else apres


def renommer_sld(texte: str | None, colonnes, signaler: Signaler) -> str | None:
    """Style SLD : noms de champs des elements PropertyName."""
    if not texte or not colonnes:
        return texte
    arbre = _arbre_xml(texte)
    modifie = False
    for el in arbre.iter():
        if isinstance(el.tag, str) and etree.QName(el).localname == "PropertyName" and el.text:
            nouveau = renommer_nom(el.text.strip(), colonnes, signaler, "SLD PropertyName")
            if nouveau != el.text.strip():
                el.text, modifie = nouveau, True
    return etree.tostring(arbre, encoding="unicode") if modifie else texte


def repointer_style(corresp: Correspondance, style: dict, signaler: Signaler) -> dict | None:
    """Nouvelles valeurs d'une ligne de layer_styles, ou None si rien ne change.
    Le style suit la cible du profil par defaut : c'est la table qu'ouvrent les
    couches des projets sans profil particulier."""
    relation = corresp.relation(style["f_table_schema"], style["f_table_name"])
    if relation is None:
        return None
    if relation.action == "signaler":
        signaler("style_signale", "relation supprimee ou archivee")
        return None
    cible, colonnes = relation.resoudre(None)
    geom = style.get("f_geometry_column")
    nouveau = {
        "f_table_schema": cible.schema,
        "f_table_name": cible.table,
        "f_geometry_column": renommer_nom(geom, colonnes, signaler, "colonne geometrique") if geom else geom,
        "styleqml": renommer_qml(style.get("styleqml"), colonnes, signaler),
        "stylesld": renommer_sld(style.get("stylesld"), colonnes, signaler),
    }
    if all(nouveau[k] == style.get(k) for k in nouveau):
        return None
    return nouveau


def traiter_styles_base(conn, corresp: Correspondance, apply: bool, lot: str,
                        rows: list[dict]) -> tuple[int, int, list[tuple[str, str]]]:
    """Styles des tables layer_styles, pour la base de la connexion
    (f_table_catalog). Une transaction par table : copie des lignes modifiees
    dans <schema>.layer_styles_bak, puis mise a jour."""
    from convert_qgis_pgservice_db import psycopg, sql

    n_styles, n_modifies, echecs = 0, 0, []
    for schema in schemas_avec_table(conn, TABLE_STYLES, "styleqml"):
        etiquette = f"{schema}.{TABLE_STYLES}"
        table = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(TABLE_STYLES))
        sauvegarde = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(TABLE_STYLES_BAK))
        types = dict(lire_lignes(
            conn,
            "select column_name::text, data_type::text from information_schema.columns "
            "where table_schema = %s and table_name = %s order by ordinal_position",
            (schema, TABLE_STYLES),
        ))
        manquantes = [c for c in COLONNES_STYLES if c not in types]
        if manquantes:
            rows.append(ligne_journal(etiquette, "styles_non_traites", f"colonnes absentes : {', '.join(manquantes)}"))
            continue
        avec_sld, avec_nom = "stylesld" in types, "stylename" in types
        try:
            with conn.cursor() as cur:
                lecture = sql.SQL(
                    "select id, f_table_schema, f_table_name, f_geometry_column, styleqml::text, {}, {} "
                    "from {} where f_table_catalog = current_database()" + (" for update" if apply else "")
                ).format(
                    sql.SQL("stylesld::text") if avec_sld else sql.SQL("null"),
                    sql.SQL("stylename::text") if avec_nom else sql.SQL("null"),
                    table,
                )
                cur.execute(lecture)
                changements = []
                for id_style, f_schema, f_table, f_geom, qml, sld, nom_style in cur.fetchall():
                    n_styles += 1
                    ancienne = f"{f_schema}.{f_table}"

                    def signaler(statut, detail, _id=id_style, _nom=nom_style, _anc=ancienne):
                        rows.append(ligne_journal(etiquette, statut, detail, str(_id), _nom or "", _anc))

                    style = {"f_table_schema": f_schema, "f_table_name": f_table, "f_geometry_column": f_geom,
                             "styleqml": qml, "stylesld": sld}
                    nouveau = repointer_style(corresp, style, signaler)
                    if nouveau is None:
                        continue
                    changements.append((id_style, nouveau))
                    rows.append(ligne_journal(etiquette, "style_repointe", "", str(id_style), nom_style or "", ancienne,
                                              f"{nouveau['f_table_schema']}.{nouveau['f_table_name']}"))
                if not changements or not apply:
                    conn.rollback()
                    n_modifies += len(changements)
                    if changements:
                        print(f"  [ ] {etiquette} : {len(changements)} style(s) seraient repointes (simulation)")
                    continue
                cur.execute(sql.SQL("create table if not exists {} (like {})").format(sauvegarde, table))
                cur.execute(sql.SQL("alter table {} add column if not exists sauvegarde_le timestamptz not null default now()").format(sauvegarde))
                cur.execute(sql.SQL("alter table {} add column if not exists lot text").format(sauvegarde))
                colonnes = sql.SQL(", ").join(sql.Identifier(c) for c in types)
                cur.execute(
                    sql.SQL("insert into {} ({}, lot) select {}, %s from {} where id = any(%s)").format(
                        sauvegarde, colonnes, colonnes, table),
                    (lot, [c[0] for c in changements]),
                )

                def valeur_xml(colonne):
                    return sql.SQL("xmlparse(document %s)") if types.get(colonne) == "xml" else sql.SQL("%s")

                maj = sql.SQL("update {} set f_table_schema = %s, f_table_name = %s, f_geometry_column = %s, "
                              "styleqml = {}{} where id = %s").format(
                    table, valeur_xml("styleqml"),
                    sql.SQL(", stylesld = {}").format(valeur_xml("stylesld")) if avec_sld else sql.SQL(""),
                )
                for id_style, n in changements:
                    params = [n["f_table_schema"], n["f_table_name"], n["f_geometry_column"], n["styleqml"]]
                    params += [n["stylesld"]] if avec_sld else []
                    cur.execute(maj, params + [id_style])
            conn.commit()
            n_modifies += len(changements)
            print(f"  [x] {etiquette} : {len(changements)} style(s) repointe(s)")
        except psycopg.Error as exc:
            conn.rollback()
            print(f"  [!] {etiquette} : ecriture impossible ({str(exc).strip()})", file=sys.stderr)
            echecs.append((etiquette, str(exc).strip()))
    return n_styles, n_modifies, echecs


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("racine", type=Path, nargs="?", help="Dossier racine des projets QGIS")
    parser.add_argument("--liste", type=Path, help="Fichier texte listant les projets, un chemin par ligne")
    parser.add_argument("--base", action="store_true",
                        help="Traiter aussi, dans la base de --conn, les projets des tables qgis_projects "
                             "et les styles des tables layer_styles")
    parser.add_argument("--schema-projets", dest="schemas_projets", action="append", default=[], metavar="NOM",
                        help="Avec --base : schema contenant une table qgis_projects, repetable (defaut : tous)")
    parser.add_argument("--conn", required=True, help='Connexion a la base qui porte la correspondance (ex: "service=sig")')
    parser.add_argument("-W", action="store_true", dest="demander_mdp", help="Demander le mot de passe")
    parser.add_argument("--schema", default=SCHEMA_DEFAUT, help=f"Schema des tables de correspondance (defaut : {SCHEMA_DEFAUT})")
    parser.add_argument("--service", dest="services", action="append", default=[], metavar="NOM",
                        help="Service des couches a traiter, repetable")
    parser.add_argument("--dbname", dest="dbnames", action="append", default=[], metavar="NOM",
                        help="Base (dbname=) des couches a traiter, repetable")
    parser.add_argument("--lot", dest="lots", action="append", default=[], metavar="LOT",
                        help="Ne traiter que les relations de ce lot, repetable")
    parser.add_argument("--apply", action="store_true", help="Ecrit reellement (defaut : simulation)")
    parser.add_argument("--backup-dir", type=Path, default=None,
                        help=f"Dossier de sauvegarde des fichiers (defaut en mode dossier : <racine>/{BACKUP_DIRNAME})")
    parser.add_argument("--log", type=Path, default=Path("journal_repointage.csv"))
    args = parser.parse_args()

    if args.racine and args.liste:
        sys.exit("Indiquer soit un dossier racine, soit --liste, pas les deux.")
    if not (args.racine or args.liste or args.base):
        sys.exit("Indiquer un dossier racine, --liste ou --base.")
    if args.schemas_projets and not args.base:
        sys.exit("--schema-projets ne sert qu'avec --base.")
    if not args.services and not args.dbnames:
        sys.exit("Indiquer la base visee avec --service et/ou --dbname : seules ses couches sont repointees.")
    if args.liste and args.apply and not args.backup_dir:
        sys.exit("En mode --liste, indiquer explicitement --backup-dir.")

    from convert_qgis_pgservice_db import connecter  # psycopg n'est requis qu'ici

    horodatage = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    lot = f"{horodatage}_repointage"
    rows: list[dict] = []
    n_fichiers = fichiers_modifies = n_illisibles = 0
    echecs: list[tuple[str, str]] = []
    bilan_base: list[str] = []
    backup_dir = None

    conn = connecter(args.conn, args.demander_mdp)
    try:
        corresp = charger_correspondance(conn, args.schema, set(args.lots) or None)
        erreurs = corresp.controler()
        if erreurs:
            print("Correspondance incoherente, rien n'a ete modifie :", file=sys.stderr)
            for e in erreurs:
                print(f"  - {e}", file=sys.stderr)
            sys.exit(2)
        print(f"{len(corresp.relations)} relation(s) chargee(s) depuis {args.schema}, {len(corresp.regles)} regle(s) de profil.")
        projet = Projet(corresp, set(args.services), set(args.dbnames), charger_cles_primaires(conn))

        if args.racine or args.liste:
            base_sauvegarde = args.backup_dir or (args.racine / BACKUP_DIRNAME if args.racine else None)
            backup_dir = base_sauvegarde / horodatage if base_sauvegarde else None
            projets = collecter_projets(args.racine, args.liste, base_sauvegarde)
            n_fichiers = len(projets)
            for path in projets:
                try:
                    nouveau, nb = traiter_fichier(path, projet, rows)
                except (etree.XMLSyntaxError, zipfile.BadZipFile, OSError) as exc:
                    print(f"  [!] {path} : illisible ({exc.__class__.__name__}: {exc})", file=sys.stderr)
                    n_illisibles += 1
                    continue
                if nouveau is None:
                    continue
                if not args.apply:
                    fichiers_modifies += 1
                    print(f"  [ ] {path} : {nb} couche(s) seraient repointees (simulation)")
                    continue
                try:
                    dest = backup_dir / nom_sauvegarde(path, args.racine)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(path.read_bytes())
                    write_atomic(path, nouveau)
                except OSError as exc:
                    print(f"  [!] {path} : ecriture impossible ({exc.__class__.__name__}: {exc})", file=sys.stderr)
                    echecs.append((str(path), f"{exc.__class__.__name__}: {exc}"))
                    continue
                fichiers_modifies += 1
                print(f"  [x] {path} : {nb} couche(s) repointee(s)")

        if args.base:
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute("set lock_timeout = '10s'")
            conn.commit()
            disponibles = schemas_avec_table(conn, "qgis_projects", "content")
            absents = [s for s in args.schemas_projets if s not in disponibles]
            if absents:
                sys.exit(f"Pas de table qgis_projects lisible dans : {', '.join(absents)}")
            schemas = args.schemas_projets or disponibles
            print(f"Tables qgis_projects : {', '.join(schemas) or 'aucune'}")
            nb_base, modifies_base, echecs_base = traiter_projets_base(conn, projet, schemas, args.apply, lot, rows)
            echecs += echecs_base
            nb_styles, styles_modifies, echecs_styles = traiter_styles_base(conn, corresp, args.apply, lot, rows)
            echecs += echecs_styles
            bilan_base.append(f"{nb_base} projet(s) en base parcouru(s), {modifies_base} "
                              f"{'repointe(s)' if args.apply else 'a repointer'}.")
            bilan_base.append(f"{nb_styles} style(s) en base parcouru(s), {styles_modifies} "
                              f"{'repointe(s)' if args.apply else 'a repointer'}.")
    finally:
        conn.close()

    with args.log.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    par_statut: dict[str, int] = {}
    for row in rows:
        par_statut[row["statut"]] = par_statut.get(row["statut"], 0) + 1

    print()
    if args.racine or args.liste:
        print(f"{n_fichiers} fichier(s) projet parcouru(s) ({n_illisibles} illisible(s)), {fichiers_modifies} "
              f"{'repointe(s)' if args.apply else 'a repointer'}.")
    for texte in bilan_base:
        print(texte)
    print(f"Journal detaille : {args.log}\n")
    print("Repartition par statut :")
    for statut, n in sorted(par_statut.items(), key=lambda kv: -kv[1]):
        print(f"  {statut} : {n}")
    if echecs:
        print(f"\n{len(echecs)} element(s) non ecrit(s) (verrouilles ou inaccessibles) :")
        for etiquette, motif in echecs:
            print(f"  {etiquette} : {motif}")
        print("Relancer le script sur ces elements une fois les projets fermes.")
    if not args.apply:
        print("\nSimulation uniquement, rien n'a ete ecrit. Relancer avec --apply pour repointer reellement.")
    else:
        if backup_dir and fichiers_modifies:
            print(f"\nSauvegardes des fichiers dans {backup_dir}")
        if args.base:
            print(f"Sauvegardes en base dans <schema>.qgis_projects_bak et <schema>.{TABLE_STYLES_BAK}, lot {lot}")
    sys.exit(1 if echecs else 0)


if __name__ == "__main__":
    main()

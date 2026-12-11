import io
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lxml import etree  # noqa: E402

from repoint_qgis import (  # noqa: E402
    Correspondance,
    Projet,
    SourcePg,
    collecter_projets,
    ecrire_cle,
    lire_cle,
    renommer_champs_couche,
    renommer_qml,
    renommer_sld,
    repointer_style,
    renommer_expression,
    renommer_gabarit,
    renommer_sql,
    traiter_fichier,
)

DS_CANA = (
    "service='sig' sslmode=disable key='gid' estimatedmetadata=true srid=2154 type=LineString "
    "checkPrimaryKeyUnicity='1' table=\"reseaux\".\"Canalisation AEP\" (the_geom) "
    "sql=\"Diametre\" > 100 AND materiau = 'PVC'"
)
DS_SECTEUR = "service='sig' key='id' srid=2154 type=Polygon table=\"reseaux\".\"Secteur\" (geom)"
DS_PARCELLE = "service='sig' key='geo_parcelle' srid=2154 type=MultiPolygon table=\"cadastre_2025\".\"parcelle_info\" (geom)"
DS_TEST = "service='sig' key='id' table=\"test\".\"essai_buffer\" (geom)"
DS_AUTRE_BASE = "service='autre' key='gid' table=\"reseaux\".\"Canalisation AEP\" (the_geom)"

PROJET = f"""<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis version="3.34.3-Prizren">
  <layer-tree-group>
    <layer-tree-layer id="cana_1" name="Canalisations" source="{DS_CANA.replace('"', '&quot;')}" providerKey="postgres"/>
  </layer-tree-group>
  <relations>
    <relation id="rel_1" referencingLayer="cana_1" referencedLayer="secteur_1" strength="Association">
      <fieldRef referencingField="Secteur" referencedField="id"/>
    </relation>
  </relations>
  <projectlayers>
    <maplayer type="vector">
      <id>cana_1</id>
      <datasource>{DS_CANA.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')}</datasource>
      <layername>Canalisations</layername>
      <provider encoding="">postgres</provider>
      <vectorjoins>
        <join targetFieldName="Secteur" joinLayerId="secteur_1" joinFieldName="id">
          <joinFieldsSubset><field name="Nom secteur"/></joinFieldsSubset>
        </join>
      </vectorjoins>
      <expressionfields><field name="secteur_maj" expression="upper(&quot;Secteurs_Nom secteur&quot;)"/></expressionfields>
      <renderer-v2 type="categorizedSymbol" attr="Diametre"/>
      <labeling type="simple"><settings><text-style fieldName="concat(&quot;Date pose&quot;, ' - ', materiau)" isExpression="1"/></settings></labeling>
      <fieldConfiguration>
        <field name="gid"/>
        <field name="Diametre"/>
        <field name="Date pose"/>
        <field name="commentaire_old"/>
        <field name="Secteur">
          <editWidget type="ValueRelation">
            <config><Option type="Map">
              <Option name="Layer" type="QString" value="secteur_1"/>
              <Option name="LayerSource" type="QString" value="{DS_SECTEUR.replace('"', '&quot;')}"/>
              <Option name="Key" type="QString" value="id"/>
              <Option name="Value" type="QString" value="Nom secteur"/>
              <Option name="Group" type="QString" value="Nom secteur"/>
              <Option name="Description" type="QString" value="upper(&quot;Nom secteur&quot;)"/>
              <Option name="FilterExpression" type="QString" value="&quot;Nom secteur&quot; &lt;&gt; '' and id = current_value('Secteur')"/>
            </Option></config>
          </editWidget>
        </field>
      </fieldConfiguration>
      <aliases>
        <alias field="Diametre" index="1" name="Diamètre (mm)"/>
        <alias field="commentaire_old" index="3" name=""/>
      </aliases>
      <attributetableconfig><columns><column type="field" name="Date pose" hidden="0"/><column type="actions" hidden="1"/></columns></attributetableconfig>
      <attributeEditorForm><attributeEditorField name="commentaire_old" index="3"/></attributeEditorForm>
      <previewExpression>"gid" || ' ' || Diametre</previewExpression>
      <mapTip enabled="1">L'eau : [% "Diametre" %] mm</mapTip>
      <referencedLayers>
        <relation id="rel_1" layerId="secteur_1" strength="Association"><fieldRef referencingField="Secteur" referencedField="id"/></relation>
      </referencedLayers>
    </maplayer>
    <maplayer type="vector">
      <id>secteur_1</id>
      <datasource>{DS_SECTEUR}</datasource>
      <layername>Secteurs</layername>
      <provider>postgres</provider>
      <referencingLayers>
        <relation id="rel_1" layerId="cana_1" strength="Association"><fieldRef referencingField="Secteur" referencedField="id"/></relation>
      </referencingLayers>
    </maplayer>
    <maplayer type="vector">
      <id>parcelle_1</id>
      <datasource>{DS_PARCELLE}</datasource>
      <layername>Parcelles</layername>
      <provider>postgres</provider>
      <fieldConfiguration><field name="proprietaire"/><field name="geo_parcelle"/></fieldConfiguration>
      <previewExpression>"proprietaire"</previewExpression>
    </maplayer>
    <maplayer type="vector">
      <id>test_1</id>
      <datasource>{DS_TEST}</datasource>
      <layername>Essai</layername>
      <provider>postgres</provider>
    </maplayer>
    <maplayer type="vector">
      <id>autre_1</id>
      <datasource>{DS_AUTRE_BASE}</datasource>
      <layername>Autre base</layername>
      <provider>postgres</provider>
    </maplayer>
  </projectlayers>
  <Layouts>
    <Layout name="Plan reseau">
      <LayoutItem type="65641" labelText="Plus gros : [% maximum(&quot;Diametre&quot;) %] mm"/>
      <LayoutMultiFrame type="65649" vectorLayer="cana_1" source="0"><displayColumns><column attribute="Diametre"/></displayColumns></LayoutMultiFrame>
    </Layout>
  </Layouts>
</qgis>
"""


def correspondance(lots=None) -> Correspondance:
    relations = [
        dict(id=1, lot="eau", ancien_schema="reseaux", ancienne_table="Canalisation AEP",
             nouveau_schema="eau", nouvelle_table="aep_canalisation", action="repointer"),
        dict(id=2, lot="eau", ancien_schema="reseaux", ancienne_table="Secteur",
             nouveau_schema="eau", nouvelle_table="aep_secteur", action="repointer"),
        dict(id=3, lot="cadastre", ancien_schema="cadastre_2025", ancienne_table="parcelle_info",
             nouveau_schema="ref_cadastre", nouvelle_table="parcelle_info", action="repointer"),
        dict(id=4, lot="divers", ancien_schema="test", ancienne_table="essai_buffer",
             nouveau_schema=None, nouvelle_table=None, action="signaler"),
    ]
    cibles = [
        dict(relation_id=1, profil=None, nouveau_schema="eau", nouvelle_table="aep_canalisation",
             cle="id", type_geom="MultiLineString", srid=None),
        dict(relation_id=3, profil=None, nouveau_schema="ref_cadastre_nn", nouvelle_table="parcelle",
             cle="geo_parcelle", type_geom=None, srid=None),
        dict(relation_id=3, profil="cadastre_proprietaires", nouveau_schema="ref_cadastre",
             nouvelle_table="parcelle_info", cle=None, type_geom=None, srid=None),
    ]
    colonnes = [
        dict(relation_id=1, profil=None, ancienne_colonne="gid", nouvelle_colonne="id"),
        dict(relation_id=1, profil=None, ancienne_colonne="Diametre", nouvelle_colonne="diametre_mm"),
        dict(relation_id=1, profil=None, ancienne_colonne="Date pose", nouvelle_colonne="date_pose"),
        dict(relation_id=1, profil=None, ancienne_colonne="the_geom", nouvelle_colonne="geom"),
        dict(relation_id=1, profil=None, ancienne_colonne="commentaire_old", nouvelle_colonne=None),
        dict(relation_id=1, profil=None, ancienne_colonne="Secteur", nouvelle_colonne="secteur_id"),
        dict(relation_id=2, profil=None, ancienne_colonne="Nom secteur", nouvelle_colonne="nom"),
        dict(relation_id=3, profil=None, ancienne_colonne="proprietaire", nouvelle_colonne=None),
        dict(relation_id=3, profil="cadastre_proprietaires", ancienne_colonne="proprietaire",
             nouvelle_colonne="proprietaire"),
    ]
    regles = [dict(ordre=10, motif="*/foncier/*", profil="cadastre_proprietaires")]
    return Correspondance.depuis_lignes(relations, cibles, colonnes, regles, lots)


def repointer(chemin="//serveur/sig/eau/projet.qgs", xml=PROJET, lots=None):
    rows = []
    projet = Projet(correspondance(lots), {"sig"}, set())
    nouveau, nb = projet.traiter(xml.encode("utf-8"), chemin, chemin, rows)
    return nouveau, nb, rows


def couche(root, id_couche):
    return next(m for m in root.iter("maplayer") if m.findtext("id") == id_couche)


def test_controle_correspondance_valide():
    assert correspondance().controler() == []


def test_controle_detecte_doublon_apres_profil():
    c = correspondance()
    rel = c.relation("reseaux", "Canalisation AEP")
    rel.colonnes.setdefault("saisie", {})["Date pose"] = "diametre_mm"
    assert any("diametre_mm" in e for e in c.controler())


def test_source_repointee():
    nouveau, nb, rows = repointer()
    root = etree.fromstring(nouveau)
    ds = couche(root, "cana_1").findtext("datasource")
    assert 'table="eau"."aep_canalisation" (geom)' in ds
    assert "key='id'" in ds
    assert "type=MultiLineString" in ds
    assert "srid=2154" in ds
    assert ds.endswith("sql=\"diametre_mm\" > 100 AND materiau = 'PVC'")
    assert nb == 3  # canalisations, secteurs, parcelles


def test_champs_de_la_couche():
    nouveau, _, _ = repointer()
    cana = couche(etree.fromstring(nouveau), "cana_1")
    noms = [f.get("name") for f in cana.iterfind("fieldConfiguration/field")]
    assert noms == ["id", "diametre_mm", "date_pose", "commentaire_old", "secteur_id"]
    assert cana.find("aliases/alias").get("field") == "diametre_mm"
    assert cana.find("renderer-v2").get("attr") == "diametre_mm"
    assert cana.find(".//text-style").get("fieldName") == "concat(\"date_pose\", ' - ', materiau)"
    assert cana.find(".//column[@type='field']").get("name") == "date_pose"
    assert cana.findtext("previewExpression") == "\"id\" || ' ' || diametre_mm"
    assert cana.findtext("mapTip") == "L'eau : [% \"diametre_mm\" %] mm"
    assert cana.find(".//vectorjoins/join").get("targetFieldName") == "secteur_id"


def test_references_entre_couches():
    nouveau, _, _ = repointer()
    root = etree.fromstring(nouveau)
    join = root.find(".//vectorjoins/join")
    assert join.get("joinFieldName") == "id"
    assert join.find(".//field").get("name") == "nom"
    # Champ joint utilise dans la couche qui porte la jointure (prefixe par defaut : nom de la couche jointe)
    assert root.find(".//expressionfields/field").get("expression") == 'upper("Secteurs_nom")'
    ref = root.find(".//relations/relation/fieldRef")
    assert ref.get("referencingField") == "secteur_id"
    # Copies de la relation dans chaque couche : le champ de la fille est renomme des deux cotes.
    for porteuse in ("cana_1", "secteur_1"):
        ref = couche(root, porteuse).find(".//relation/fieldRef")
        assert (ref.get("referencingField"), ref.get("referencedField")) == ("secteur_id", "id")
    options = {o.get("name"): o.get("value") for o in root.iter("Option") if o.get("name")}
    assert options["Value"] == "nom"
    assert options["Group"] == "nom"
    assert options["Description"] == 'upper("nom")'
    # current_value() designe un champ du formulaire (canalisations), le reste un champ des secteurs.
    assert options["FilterExpression"] == "\"nom\" <> '' and id = current_value('secteur_id')"
    assert 'table="eau"."aep_secteur"' in options["LayerSource"]
    assert 'table="eau"."aep_canalisation"' in root.find(".//layer-tree-layer").get("source")


def test_profil_par_defaut_et_profil_autorise():
    nouveau, _, rows = repointer()
    ds = couche(etree.fromstring(nouveau), "parcelle_1").findtext("datasource")
    assert 'table="ref_cadastre_nn"."parcelle"' in ds
    assert any(r["statut"] == "champ_absent" and "proprietaire" in r["detail"] for r in rows)

    nouveau, _, rows = repointer("//serveur/sig/foncier/projet.qgs")
    ds = couche(etree.fromstring(nouveau), "parcelle_1").findtext("datasource")
    assert 'table="ref_cadastre"."parcelle_info"' in ds
    assert not any(r["statut"] == "champ_absent" and r["id_couche"] == "parcelle_1" for r in rows)


def test_signalements():
    nouveau, _, rows = repointer()
    statuts = {(r["id_couche"], r["statut"]) for r in rows}
    assert ("test_1", "signalee") in statuts
    assert ("cana_1", "champ_absent") in statuts
    # Les reglages ecrits pour chaque champ ne sont pas signales, seuls les usages le sont.
    absents = [r["detail"] for r in rows if r["statut"] == "champ_absent" and r["id_couche"] == "cana_1"]
    assert absents == ["attributeEditorField@name : commentaire_old"]
    assert ("cana_1", "nom_nu_remplace") in statuts
    # Table attributaire reecrite ; etiquette hors atlas : on ne sait pas de quelle couche elle parle.
    a_verifier = [r["detail"] for r in rows if r["statut"] == "mise_en_page_a_verifier"]
    assert a_verifier == ["mise en page Plan reseau : anciens noms de champs encore cites Diametre"]
    root = etree.fromstring(nouveau)
    assert root.find(".//LayoutMultiFrame/displayColumns/column").get("attribute") == "diametre_mm"
    assert couche(root, "test_1").findtext("datasource") == DS_TEST


def test_autre_base_non_touchee():
    nouveau, _, _ = repointer()
    assert couche(etree.fromstring(nouveau), "autre_1").findtext("datasource") == DS_AUTRE_BASE


def test_rejeu_sans_effet():
    nouveau, _, _ = repointer()
    encore, nb, _ = repointer(xml=nouveau.decode("utf-8"))
    assert encore is None and nb == 0


def test_lot():
    nouveau, _, _ = repointer(lots={"cadastre"})
    root = etree.fromstring(nouveau)
    assert couche(root, "cana_1").findtext("datasource") == DS_CANA
    assert "ref_cadastre_nn" in couche(root, "parcelle_1").findtext("datasource")


def test_qgz(tmp_path):
    chemin = tmp_path / "projet.qgz"
    with zipfile.ZipFile(chemin, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("projet.qgs", PROJET)
        z.writestr("projet.qgd", b"donnees auxiliaires")
    rows = []
    nouveau, nb = traiter_fichier(chemin, Projet(correspondance(), {"sig"}, set()), rows)
    with zipfile.ZipFile(io.BytesIO(nouveau)) as z:
        assert sorted(z.namelist()) == ["projet.qgd", "projet.qgs"]
        assert b"aep_canalisation" in z.read("projet.qgs")
        assert z.read("projet.qgd") == b"donnees auxiliaires"
    assert nb == 3


def test_expression_chaines_et_fonctions():
    cols = {"nom": "libelle", "Date pose": "date_pose"}
    log = []
    sig = lambda s, d: log.append(s)
    assert renommer_expression("upper(nom) || 'nom' || @nom", cols, sig, "t") == "upper(libelle) || 'nom' || @nom"
    assert renommer_expression("nom(3)", cols, sig, "t") == "nom(3)"
    assert renommer_expression("$id = id", {"id": "gid"}, sig, "t") == "$id = gid"
    assert renommer_gabarit("<b>nom</b> [% \"Date pose\" %]", cols, sig, "t") == "<b>nom</b> [% \"date_pose\" %]"


def test_diagrammes_et_proprietes_definies_par_les_donnees():
    m = etree.fromstring("""<maplayer>
      <LinearlyInterpolatedDiagramRenderer classificationField="Diametre"/>
      <LinearlyInterpolatedDiagramRenderer classificationAttributeExpression="&quot;Diametre&quot; / 10"/>
      <data-defined-properties><Option type="Map"><Option name="properties" type="Map">
        <Option name="size" type="Map"><Option name="field" type="QString" value="Diametre"/><Option name="type" type="int" value="2"/></Option>
        <Option name="color" type="Map"><Option name="expression" type="QString" value="&quot;Date pose&quot; is null"/><Option name="type" type="int" value="3"/></Option>
      </Option></Option></data-defined-properties>
    </maplayer>""")
    renommer_champs_couche(m, {"Diametre": "diametre_mm", "Date pose": "date_pose"}, lambda *_: None)
    rendus = m.findall("LinearlyInterpolatedDiagramRenderer")
    assert rendus[0].get("classificationField") == "diametre_mm"
    assert rendus[1].get("classificationAttributeExpression") == '"diametre_mm" / 10'
    options = {o.get("name"): o.get("value") for o in m.iter("Option") if o.get("value")}
    assert options["field"] == "diametre_mm"
    assert options["expression"] == '"date_pose" is null'


def test_sauvegardes_exclues(tmp_path):
    (tmp_path / "eau").mkdir()
    (tmp_path / "eau" / "projet.qgs").write_text("x")
    for dossier in ("sauvegardes/20261201_100000", "sauvegardes/20261205_100000", "_backup_switch_service/1"):
        (tmp_path / dossier).mkdir(parents=True)
        (tmp_path / dossier / "projet.qgs").write_text("x")
    assert collecter_projets(tmp_path, None, tmp_path / "sauvegardes") == [tmp_path / "eau" / "projet.qgs"]


def test_sql_minuscules():
    cols = {"diametre": "diametre_mm", "Materiau": "materiau"}
    sig = lambda s, d: None
    assert renommer_sql("Diametre > 1 and \"Materiau\" = 'X'", cols, sig, "t") == "diametre_mm > 1 and \"materiau\" = 'X'"
    # Sans guillemets, Materiau designe la colonne materiau, pas "Materiau" : inchange.
    assert renommer_sql("Materiau = 'X'", cols, sig, "t") == "Materiau = 'X'"


def test_source_lecture_ecriture():
    s = SourcePg.lire(DS_CANA)
    assert (s.schema, s.table, s.geom) == ("reseaux", "Canalisation AEP", "the_geom")
    assert s.ecrire() == DS_CANA
    assert SourcePg.lire('service=sig table="(select 1)" ') is None


def test_echappement_comme_qgis():
    # QGIS ecrit \' et \\ dans une valeur entre apostrophes : lecture et ecriture alignees.
    s = SourcePg.lire("service='sig' key='gid' srid=2154 table=\"a\".\"b\" (geom)")
    s.poser_param("key", ecrire_cle(["l'id\\x"]))
    assert "key='l\\'id\\\\x'" in s.ecrire()
    relue = SourcePg.lire(s.ecrire())
    assert lire_cle(relue.param("key")) == ["l'id\\x"]
    assert relue.param("srid") == "2154"


ATLAS = f"""<qgis>
  <relations><relation id="rel_1" referencingLayer="cana_1" referencedLayer="secteur_1"/></relations>
  <projectlayers>
    <maplayer><id>cana_1</id><datasource>{DS_CANA.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')}</datasource>
      <layername>Canalisations</layername><provider>postgres</provider></maplayer>
    <maplayer><id>secteur_1</id><datasource>{DS_SECTEUR}</datasource><layername>Secteurs</layername><provider>postgres</provider></maplayer>
  </projectlayers>
  <Layouts>
    <Layout name="Atlas secteurs">
      <LayoutItem type="65641" labelText="Secteur [% &quot;Nom secteur&quot; %] ([% id %])"/>
      <LayoutMultiFrame type="65651" evaluateExpressions="true" html="&lt;h1&gt;[% upper(&quot;Nom secteur&quot;) %]&lt;/h1&gt;"/>
      <LayoutItem type="65639"><LayoutObject><dataDefinedProperties><Option type="Map"><Option name="properties" type="Map">
        <Option name="dataDefinedMapScale" type="Map"><Option name="expression" type="QString" value="case when &quot;Nom secteur&quot; = 'Port' then 500 else 2000 end"/></Option>
      </Option></Option></dataDefinedProperties></LayoutObject></LayoutItem>
      <LayoutMultiFrame type="65649" vectorLayer="cana_1" vectorLayerSource="ancienne" source="2" relationId="rel_1"
          featureFilter="&quot;Diametre&quot; &gt; 50">
        <displayColumns><column attribute="Diametre"/><column attribute="&quot;Date pose&quot; || ' (' || materiau || ')'"/></displayColumns>
        <sortColumns><column attribute="Date pose"/></sortColumns>
      </LayoutMultiFrame>
      <LayoutMultiFrame type="65649" vectorLayer="secteur_1" source="1"><displayColumns><column attribute="Nom secteur"/></displayColumns></LayoutMultiFrame>
      <Atlas enabled="1" coverageLayer="secteur_1" coverageLayerSource="ancienne" pageNameExpression="Nom secteur"
          filenamePattern="'atlas_' || &quot;Nom secteur&quot;" sortKey="&quot;Nom secteur&quot;" featureFilter="&quot;Nom secteur&quot; is not null"/>
    </Layout>
  </Layouts>
</qgis>
"""


def test_mise_en_page_atlas_et_tables():
    nouveau, _, rows = repointer(xml=ATLAS)
    root = etree.fromstring(nouveau)
    atlas = root.find(".//Atlas")
    assert atlas.get("pageNameExpression") == "nom"
    assert atlas.get("filenamePattern") == "'atlas_' || \"nom\""
    assert atlas.get("sortKey") == '"nom"'
    assert atlas.get("featureFilter") == '"nom" is not null'
    assert 'table="eau"."aep_secteur"' in atlas.get("coverageLayerSource")
    assert root.find(".//LayoutItem[@type='65641']").get("labelText") == 'Secteur [% "nom" %] ([% id %])'
    assert root.find(".//LayoutMultiFrame[@type='65651']").get("html") == '<h1>[% upper("nom") %]</h1>'
    assert "\"nom\" = 'Port'" in root.find(".//Option[@name='expression']").get("value")
    # Table des entites filles (relation) : champs de la couche fille.
    filles = root.find(".//LayoutMultiFrame[@relationId='rel_1']")
    assert [c.get("attribute") for c in filles.iter("column")] == [
        "diametre_mm", "\"date_pose\" || ' (' || materiau || ')'", "date_pose"]
    assert filles.get("featureFilter") == '"diametre_mm" > 50'
    assert 'table="eau"."aep_canalisation"' in filles.get("vectorLayerSource")
    # Table de l'entite courante de l'atlas
    assert root.find(".//LayoutMultiFrame[@source='1']/displayColumns/column").get("attribute") == "nom"
    assert not [r for r in rows if r["statut"] == "mise_en_page_a_verifier"]


def test_cle_tid_remplacee_par_la_cle_primaire():
    ds = "service='sig' key='tid' srid=2154 type=Polygon table=\"reseaux\".\"Secteur\" (geom)"
    xml = f"<qgis><projectlayers><maplayer><id>s</id><datasource>{ds}</datasource><layername>S</layername>" \
          "<provider>postgres</provider></maplayer></projectlayers></qgis>"
    rows = []
    projet = Projet(correspondance(), {"sig"}, set(), {("eau", "aep_secteur"): ["id_reorga"]})
    nouveau, _ = projet.traiter(xml.encode(), "p.qgs", "p.qgs", rows)
    assert "key='id_reorga'" in etree.fromstring(nouveau).findtext(".//datasource")
    assert any(r["statut"] == "cle_tid_remplacee" for r in rows)
    # Sans cle primaire connue, tid reste.
    nouveau, _ = Projet(correspondance(), {"sig"}, set()).traiter(xml.encode(), "p.qgs", "p.qgs", [])
    assert "key='tid'" in etree.fromstring(nouveau).findtext(".//datasource")


QML = """<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>
<qgis version="3.40.10" styleCategories="AllStyleCategories">
  <renderer-v2 type="categorizedSymbol" attr="Diametre"/>
  <labeling type="simple"><settings><text-style fieldName="Date pose" isExpression="0"/></settings></labeling>
  <aliases><alias field="Diametre" index="0" name="Diametre (mm)"/></aliases>
  <previewExpression>"gid"</previewExpression>
</qgis>"""
SLD = """<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" version="1.1.0">
<ogc:Filter><ogc:PropertyIsEqualTo><ogc:PropertyName>Diametre</ogc:PropertyName><ogc:Literal>100</ogc:Literal></ogc:PropertyIsEqualTo></ogc:Filter>
</StyledLayerDescriptor>"""


def test_style_en_base():
    style = {"f_table_schema": "reseaux", "f_table_name": "Canalisation AEP", "f_geometry_column": "the_geom",
             "styleqml": QML, "stylesld": SLD}
    nouveau = repointer_style(correspondance(), style, lambda *_: None)
    assert (nouveau["f_table_schema"], nouveau["f_table_name"], nouveau["f_geometry_column"]) == (
        "eau", "aep_canalisation", "geom")
    qml = etree.fromstring(nouveau["styleqml"].encode())
    assert qml.find("renderer-v2").get("attr") == "diametre_mm"
    assert qml.find(".//text-style").get("fieldName") == "date_pose"
    assert qml.find(".//alias").get("field") == "diametre_mm"
    assert qml.findtext("previewExpression") == '"id"'
    assert nouveau["styleqml"].startswith("<!DOCTYPE qgis")
    assert "<ogc:PropertyName>diametre_mm</ogc:PropertyName>" in nouveau["stylesld"]
    # Style d'une table qui ne bouge pas, ou d'une relation a signaler
    assert repointer_style(correspondance(), dict(style, f_table_schema="autre"), lambda *_: None) is None
    log = []
    style_test = dict(style, f_table_schema="test", f_table_name="essai_buffer")
    assert repointer_style(correspondance(), style_test, lambda s, d: log.append(s)) is None
    assert log == ["style_signale"]


def test_style_sans_renommage_inchange():
    assert renommer_qml(QML, {"autre": "x"}, lambda *_: None) is QML
    assert renommer_sld(SLD, {"autre": "x"}, lambda *_: None) is SLD

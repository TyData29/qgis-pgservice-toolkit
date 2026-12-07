# Tables de correspondance

Les tables de correspondance decrivent ce que deviennent les tables, vues et colonnes d'une base PostgreSQL quand on la reorganise, et ce que doit lire chaque couche QGIS selon le profil de son projet. Elles servent a repointer les projets QGIS vers les nouveaux noms.

Elles vivent dans la base reorganisee, dans le schema `reorga_cfg` (nom par defaut des outils, modifiable avec leur option `--schema`). On les cree avec [sql/correspondance.sql](../sql/correspondance.sql), qui peut etre relance sans risque. On les remplit a la main (pgAdmin, ou QGIS avec des listes deroulantes) ou par script.

Version du format : 3. Le script de creation ajoute aux tables existantes ce qui leur manque.

## Les tables

| Table | Une ligne par | Contenu |
|---|---|---|
| `profil` | profil d'acces | Nom et description : `saisie_eau`, `consultation`, `cadastre_proprietaires`... |
| `relation` | table ou vue actuelle | Nouvel emplacement physique, lot, action (`repointer` ou `signaler`), etat d'avancement, description (commentaire de la relation dans la base), note de travail. |
| `cible` | relation et profil | Relation que lit une couche selon le profil du projet, avec sa cle, son type de geometrie et son SRID. Un profil vide est la cible par defaut. |
| `colonne` | colonne renommee | Ancien et nouveau nom. Un profil vide vaut pour toutes les cibles. Un nouveau nom vide : la colonne n'existe pas dans la cible. |
| `projet_profil` | regle | Motif de chemin de projet et profil associe, examines dans l'ordre. |

Le detail de chaque colonne est dans les commentaires des tables (`COMMENT ON`), visibles dans pgAdmin et dans le gestionnaire de base de donnees de QGIS.

Chaque table a une cle technique `id`, necessaire pour editer dans pgAdmin et dans QGIS. Les liens entre tables passent par cette cle.

Les noms de schemas, tables et colonnes sont ecrits exactement comme dans la base, sans guillemets : majuscules, accents et espaces compris (`Zonage PLU`, pas `"Zonage PLU"`).

On peut ajouter des colonnes ou des tables pour un autre usage (provenance de la donnee, type cible...) : les outils ne lisent que celles decrites ici.

## Avancement

La colonne `etat` de `relation` dit ou en est la base pour chaque relation :

| Etat | La base | Pose par |
|---|---|---|
| `a_faire` | n'a pas change | valeur par defaut, script annuler |
| `applique` | relation deplacee ou renommee, vue de transition a l'ancien nom | script appliquer |
| `termine` | vue de transition retiree | script fin_transition |

Les scripts SQL generes a partir de la correspondance mettent l'etat a jour dans la meme transaction que leurs changements : l'etat suit la base ou ils ont ete passes. `etat_le` garde la date du dernier changement. Une relation traitee a la main (supprimee, par exemple) se passe a la main en `termine`.

Les lignes restent dans les tables une fois traitees : le repointage d'un projet retrouve plus tard en a encore besoin, et les noms d'arrivee qu'elles occupent restent controles. Pour ne voir que le travail en cours, filtrer sur `etat <> 'termine'` (filtre de pgAdmin ou de la couche QGIS).

La correspondance de reference est celle de la base de production. La base de test en recoit une copie avant chaque essai : une copie dans l'autre sens remettrait en production l'etat de la base de test.

## Ce que lit une couche

Pour chaque couche qui charge une relation de la table `relation` :

1. Si l'action est `signaler`, la couche n'est pas modifiee : elle est listee dans le journal.
2. Le profil du projet est celui de la premiere regle de `projet_profil` qui correspond a son chemin, dans l'ordre de `ordre`. Sans regle, le projet n'a pas de profil.
3. La cible est, dans cet ordre : la ligne de `cible` pour ce profil ; sinon la ligne de `cible` sans profil ; sinon le nouvel emplacement physique de la relation.
4. Les colonnes sont renommees selon `colonne` : la ligne du profil du projet si elle existe, sinon la ligne sans profil. Les colonnes absentes de la cible sont listees dans le journal.
5. La cle est celle de la cible si elle est donnee, sinon la cle actuelle de la couche, renommee si besoin.

Exemple : un projet de saisie eau charge les canalisations et un referentiel. Les canalisations ont une cible pour le profil `saisie_eau` (la table de saisie) : la couche y va. Le referentiel n'a qu'une cible par defaut (une vue de consultation) : la couche y va aussi.

## Motifs de projet

- Chemin complet du projet, separateurs `/`, sans distinction de casse.
- `*` remplace n'importe quelle suite de caracteres, `/` compris ; `?` remplace un caractere.
- Projet stocke en base : `pg:<schema>/<nom>`.

Exemples : `*/eau_potable/*`, `//serveur/sig/cadastre/*.qgz`, `pg:assainissement/*`.

## Controles

La base empeche deja : une relation en double, une cible ou une colonne en double pour un meme profil, deux colonnes renommees avec le meme nouveau nom pour un meme profil, une action inconnue, une relation a repointer sans destination, un profil inexistant.

Avant tout traitement, les outils controlent en plus :

- qu'aucune `cible` ni `colonne` n'est rattachee a une relation `signaler` ;
- qu'apres application des lignes de profil sur les lignes sans profil, deux colonnes n'ont pas le meme nouveau nom dans une meme cible.

Une seule erreur arrete tout, sans rien modifier.

Les tables ne sont pas comparees au contenu de la base : l'existence des relations et des colonnes cibles se verifie apres repointage, en ouvrant les projets.

## Limites

- **Pas de filtre ajoute.** Si plusieurs anciennes relations ont la meme cible (des millesimes regroupes dans une table avec une colonne `millesime`, par exemple), le filtre `sql=` de chaque couche est a ajouter a la main.
- **Pas d'enchainement.** Une couche est reecrite une fois par passage : avec A vers B et B vers C, une couche sur A va sur B, pas sur C.
- **Meme base.** Le changement de serveur ou de base passe par le service PostgreSQL (`convert_qgis_pgservice.py`, `switch_qgis_service.py`).

## Trace

Les tables changent pendant la reorganisation. Pour garder la trace de ce qui a ete applique, on les exporte avant chaque passage et on versionne l'export avec le projet :

```
pg_dump -d <base> -n reorga_cfg --data-only --inserts -f correspondance_<date>.sql
```

## Exemple

```sql
set search_path = reorga_cfg;

insert into profil (nom, description) values
    ('saisie_eau', 'Projets des agents qui saisissent les reseaux d''eau'),
    ('cadastre_proprietaires', 'Projets des agents autorises a voir les proprietaires');

insert into relation (lot, ancien_schema, ancienne_table, nouveau_schema, nouvelle_table, action) values
    ('ref', 'BDTOPO', 'Batiment', 'ref__src', 'bdtopo_batiment', 'repointer'),
    ('eau', 'reseaux', 'Canalisation AEP', 'eau__src', 'aep_canalisation', 'repointer'),
    ('cadastre', 'cadastre_2025', 'parcelle_info', 'cadastre__src_2025', 'parcelle_info', 'repointer'),
    ('divers', 'test', 'essai_buffer', null, null, 'signaler');

-- BDTOPO : les couches lisent la vue de consultation, colonnes renommees dans la vue
insert into cible (relation_id, profil_id, nouveau_schema, nouvelle_table, cle, type_geom)
select id, null, 'ref__exposed', 'batiment', 'cleabs', 'MultiPolygon'
from relation where ancien_schema = 'BDTOPO' and ancienne_table = 'Batiment';

insert into colonne (relation_id, ancienne_colonne, nouvelle_colonne)
select id, c.ancienne, c.nouvelle
from relation, (values ('HAUTEUR', 'hauteur'), ('the_geom', 'geom')) as c (ancienne, nouvelle)
where ancien_schema = 'BDTOPO' and ancienne_table = 'Batiment';

-- Canalisations : la saisie va sur la table, la consultation sur la vue
insert into cible (relation_id, profil_id, nouveau_schema, nouvelle_table, cle)
select r.id, null, 'eau__exposed', 'aep_canalisation', 'id'
from relation r where r.ancienne_table = 'Canalisation AEP';

insert into cible (relation_id, profil_id, nouveau_schema, nouvelle_table, cle)
select r.id, p.id, 'eau__src', 'aep_canalisation', 'id'
from relation r, profil p
where r.ancienne_table = 'Canalisation AEP' and p.nom = 'saisie_eau';

insert into colonne (relation_id, ancienne_colonne, nouvelle_colonne)
select id, c.ancienne, c.nouvelle
from relation, (values ('gid', 'id'), ('Date pose', 'date_pose'), ('commentaire_old', null)) as c (ancienne, nouvelle)
where ancienne_table = 'Canalisation AEP';

-- Cadastre : vue sans proprietaires par defaut, vue complete pour les agents autorises
insert into cible (relation_id, profil_id, nouveau_schema, nouvelle_table, cle)
select r.id, null, 'cadastre__exposed', 'parcelle', 'geo_parcelle'
from relation r where r.ancien_schema = 'cadastre_2025' and r.ancienne_table = 'parcelle_info';

insert into cible (relation_id, profil_id, nouveau_schema, nouvelle_table, cle)
select r.id, p.id, 'cadastre__exposed', 'parcelle_proprietaire', 'geo_parcelle'
from relation r, profil p
where r.ancien_schema = 'cadastre_2025' and r.ancienne_table = 'parcelle_info' and p.nom = 'cadastre_proprietaires';

insert into colonne (relation_id, ancienne_colonne, nouvelle_colonne)
select id, 'proprietaire', null
from relation where ancien_schema = 'cadastre_2025' and ancienne_table = 'parcelle_info';

insert into colonne (relation_id, profil_id, ancienne_colonne, nouvelle_colonne)
select r.id, p.id, 'proprietaire', 'proprietaire'
from relation r, profil p
where r.ancien_schema = 'cadastre_2025' and r.ancienne_table = 'parcelle_info' and p.nom = 'cadastre_proprietaires';

insert into projet_profil (ordre, motif, profil_id)
select 10, '*/eau_potable/*', id from profil where nom = 'saisie_eau'
union all
select 20, '*/foncier/*', id from profil where nom = 'cadastre_proprietaires';
```

- Les couches sur `BDTOPO.Batiment` vont sur la vue `ref__exposed.batiment`, quel que soit le projet.
- Les couches sur `reseaux."Canalisation AEP"` vont sur la table `eau__src.aep_canalisation` dans les projets de `eau_potable` (profil `saisie_eau`), sur la vue `eau__exposed.aep_canalisation` partout ailleurs. `gid` devient `id`, `"Date pose"` devient `date_pose`, `commentaire_old` disparait.
- `test.essai_buffer` est supprimee : les couches qui la chargent sont listees.
- Les couches sur `parcelle_info` vont sur la vue sans proprietaires, sauf dans les projets de `foncier`, qui gardent la colonne `proprietaire`.

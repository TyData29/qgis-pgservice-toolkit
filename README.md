# qgis-pgservice-toolkit

Scripts Python pour faire migrer en masse des projets QGIS (`.qgs`/`.qgz` sur disque, ou stockes en base PostgreSQL) des parametres de connexion PostgreSQL en dur (`host=`/`port=`/`dbname=`) vers un `pg_service.conf` centralise, et pour basculer ensuite ces projets entre deux services le temps d'une migration a blanc.

Ecrits pour un contexte concret : une collectivite ou une PME avec un parc de projets QGIS geres par une petite equipe, ou changer le serveur cible pour 40 projets a la main n'est pas envisageable. Le principe : le projet QGIS ne pointe plus vers `host=X port=Y dbname=Z`, mais vers `service='nom'`, dont la resolution (host, port, dbname) vit dans `pg_service.conf` sur le poste de chaque agent. Basculer un serveur revient alors a changer un fichier, pas quarante projets.

## Scripts

### convert_qgis_pgservice.py

Remplace `host=`/`port=`/`dbname=` par `service='<nom>'` dans chaque couche PostgreSQL/PostGIS d'un projet QGIS. Le reste de la chaine de connexion (`user=`, `password=`, `sslmode=`, `table=`, `key=`, `srid=`, `type=`, `sql=`...) est laisse strictement intact.

```
python convert_qgis_pgservice.py <racine> [--service prod] [--exclude-host IP] [--dbname NOM] [--apply] [--backup-dir DOSSIER] [--log FICHIER]
python convert_qgis_pgservice.py --liste panel.txt --backup-dir DOSSIER [--apply] ...
```

Idempotent : une couche deja convertie (`service=` present) est laissee de cote. Une couche en `authcfg=` est signalee pour traitement manuel. `--dbname` (repetable) restreint la conversion aux couches dont le `dbname=` figure dans la liste, ce qui permet un passage par service quand plusieurs services designent des bases differentes sur un meme host.

### convert_qgis_pgservice_db.py

Meme conversion que `convert_qgis_pgservice.py`, pour les projets enregistres en base dans des tables `qgis_projects` (stockage PostgreSQL de QGIS). Pas besoin de QGIS : le script lit la colonne `content` (un `.qgz`), la convertit et la reecrit.

```
python convert_qgis_pgservice_db.py --conn "host=10.0.0.5 port=5432 dbname=sig user=admin_sig" [-W] [--schema qgis] [--projet NOM] [--service prod] [--exclude-host IP] [--dbname NOM] [--apply] [--log FICHIER]
```

- `--conn` recoit une chaine de connexion libpq classique (ou `service=nom`). Le mot de passe est demande a l'execution si le serveur en exige un et qu'il n'est fourni ni par la chaine, ni par `pgpass.conf`. `-W` le demande d'emblee.
- Par defaut, tous les schemas qui contiennent une table `qgis_projects` sont parcourus. `--schema` et `--projet` (repetables) restreignent le perimetre.
- A chaque lancement, le contenu de chaque projet est controle : s'il ne commence pas par la signature zip (`PK`), le projet est laisse intact et journalise `contenu_non_qgz`.
- Avant modification, la ligne d'origine est copiee dans `<schema>.qgis_projects_bak` (creee au besoin), avec la date de sauvegarde et un identifiant de lot propre a l'execution. Seule la colonne `content` est modifiee.
- Chaque projet est traite dans sa propre transaction, ligne verrouillee : sauvegarde et mise a jour passent ensemble ou pas du tout.

Retour arriere d'une execution :

```sql
update <schema>.qgis_projects p
set content = b.content, metadata = b.metadata
from <schema>.qgis_projects_bak b
where b.name = p.name and b.lot = '<lot>';
```

### switch_qgis_service.py

Bascule les projets d'un nom de service a un autre, dans les deux sens. Sert a tester une migration sur un panel de projets avant de la generaliser, puis a revenir en arriere si besoin.

```
python switch_qgis_service.py <racine> --from prod --to prod_test [--apply] [--backup-dir DOSSIER] [--log FICHIER]
python switch_qgis_service.py --liste panel.txt --from prod --to prod_test --backup-dir DOSSIER [--apply] [--log FICHIER]
```

Avec `<racine>`, les sauvegardes vont par defaut dans `<racine>/_backup_switch_service/<horodatage>`. Avec `--liste`, les projets peuvent etre disperses : `--backup-dir` est alors obligatoire des que `--apply` est utilise (inutile en simulation).

Une couche qui porte deja le service cible est laissee telle quelle : relancer le script deux fois de suite ne produit rien de plus.

### repoint_qgis.py

Repointe les couches PostgreSQL des projets QGIS apres une reorganisation de la base : tables deplacees ou renommees, colonnes renommees. Les changements sont lus dans les tables de correspondance (voir plus bas), dans la base elle-meme.

```
python repoint_qgis.py <racine> --conn "service=sig" --service sig [--schema reorga_cfg] [--base] [--lot LOT] [--apply] [--backup-dir DOSSIER] [--log FICHIER]
python repoint_qgis.py --liste panel.txt --conn "service=sig" --service sig --backup-dir DOSSIER [--apply] ...
python repoint_qgis.py --base --conn "service=sig" --service sig [--schema-projets qgis] [--apply] ...
```

- Projets traites : les fichiers `.qgs`/`.qgz` d'un dossier ou d'une liste, et avec `--base` les projets stockes dans la base de `--conn`. Toutes les tables `qgis_projects` de la base sont trouvees ; `--schema-projets` (repetable) restreint le parcours.
- Avec `--base`, les styles enregistres en base suivent aussi leur table : dans chaque table `layer_styles`, les lignes de la base de `--conn` dont la table a bouge prennent le nouveau schema, la nouvelle table, la nouvelle colonne geometrique, et les noms de champs du QML et du SLD.

- Seules les couches de la base visee sont traitees : `--service` et/ou `--dbname`, au moins un des deux, repetables.
- Ce qui est reecrit : la source de la couche (schema, table, cle, colonne geometrique, type, SRID, filtre), avec la cle primaire de la cible pour une couche sans cle primaire (`key='tid'`), les noms de champs de la couche (configuration, alias, valeurs par defaut, contraintes, table attributaire, formulaire, style, etiquettes, diagrammes, proprietes definies par les donnees, champs virtuels, infobulles, actions), les references entre couches (jointures et champs joints, relations et leurs copies dans chaque couche, widgets "Relation de valeur" avec cle, valeur, groupe, tri, description et filtre, source dans l'arbre des couches), les mises en page (atlas : couche, nom de page, nom de fichier, tri et filtre ; textes, cadres HTML et proprietes evaluees pour l'entite de l'atlas ; tables attributaires : colonnes, tri, filtre).
- La cible de chaque couche depend du profil du projet : par exemple une vue sans donnees personnelles par defaut, la table complete pour les projets des agents autorises. Un projet stocke en base a pour chemin `pg:<schema>/<nom>`. Un style en base suit la cible du profil par defaut.
- Ce qui est signale dans le journal sans etre modifie : les couches et les styles des relations supprimees ou archivees, les champs absents de la cible quand ils sont utilises (style, expression, formulaire...), les mises en page qui citent encore un ancien nom de champ entre guillemets (par exemple une etiquette hors atlas), les filtres de widgets "Relation de valeur" qui utilisent `current_parent_value()`. Les noms de champs ecrits sans guillemets dans une expression sont remplaces et signales.
- `--lot` (repetable) limite le passage aux relations d'un lot.
- La correspondance est controlee avant tout traitement : une incoherence arrete le script sans rien modifier.

Les sauvegardes des fichiers vont par defaut dans `<racine>/_backup_repointage/<horodatage>`. Les dossiers `_backup_*` sous la racine et le dossier `--backup-dir` ne sont jamais parcourus. En base, la ligne d'origine est copiee dans `<schema>.qgis_projects_bak` ou `<schema>.layer_styles_bak`, avec le lot de l'execution, dans la meme transaction que la mise a jour. Retour arriere des projets : comme pour `convert_qgis_pgservice_db.py`. Retour arriere des styles :

```sql
update <schema>.layer_styles s
set f_table_schema = b.f_table_schema, f_table_name = b.f_table_name,
    f_geometry_column = b.f_geometry_column, styleqml = b.styleqml, stylesld = b.stylesld
from <schema>.layer_styles_bak b
where b.id = s.id and b.lot = '<lot>';
```

Pour une table `layer_styles` sans colonne `stylesld`, retirer `, stylesld = b.stylesld`.

Un projet ouvert pendant le repointage et enregistre ensuite ecrase la version repointee : repointer projets fermes.

Relancer le script ne change rien aux couches ni aux styles deja repointes.

QGIS lit et ecrit ses styles dans la table `layer_styles` trouvee par le `search_path`, en general celle de `public`. Il ne la cree pas si une table `layer_styles` existe deja dans un autre schema : l'enregistrement d'un style en base echoue alors.

Apres un passage, lancer `controler_projets.py` pour verifier que les projets s'ouvrent.

### controler_projets.py

Ouvre chaque projet avec QGIS, sans affichage et sans rien modifier, et liste ce qui ne marche plus : couches vecteur ou raster qui ne s'ouvrent pas, champs inconnus (style, etiquettes, diagrammes, proprietes definies par les donnees, expression d'affichage, infobulle, valeurs par defaut, contraintes, champs virtuels, table attributaire), jointures, relations et widgets "Relation de valeur" qui designent un champ ou une couche absente ou invalide.

Les couches sont ouvertes avec les controles habituels de QGIS, dont l'unicite de la cle d'une vue, comme a l'ouverture du projet par un agent.

Se lance avec le Python de QGIS, sur un poste qui accede a la base :

```
"C:\Program Files\QGIS 3.40.10\bin\python-qgis-ltr.bat" controler_projets.py <racine> [--service NOM] [--dbname NOM] [--log controle_projets.csv]
"C:\Program Files\QGIS 3.40.10\bin\python-qgis-ltr.bat" controler_projets.py --liste panel.txt ...
"C:\Program Files\QGIS 3.40.10\bin\python-qgis-ltr.bat" controler_projets.py --base "service=sig" ...
```

- `--service` et `--dbname` (repetables) limitent le controle aux couches d'une base. Sans eux, toutes les couches PostgreSQL sont controlees.
- `--base "service=sig"` controle aussi tous les projets des tables `qgis_projects` de cette base, seul ou avec un dossier ou une liste.
- Code de sortie 0 si rien a signaler, 1 sinon. Le detail est dans le journal CSV.
- Les mises en page ne sont pas controlees : `repoint_qgis.py` signale celles qui citent encore un ancien nom de champ.

### edit_qgis_datasources.py

Modifie en masse les sources PostgreSQL des couches, sur des fichiers (dossier ou `--liste`) ou sur des projets stockes en base (`--conn`, memes options et meme sauvegarde que `convert_qgis_pgservice_db.py`). Deux operations, separees ou ensemble :

- `--schema ANCIEN=NOUVEAU` (repetable ; plusieurs anciens schemas separes par des virgules, `--schema a,b,c=nouveau`) : les couches qui lisent `ANCIEN."table"` lisent `NOUVEAU."table"`, par exemple pour passer d'un ancien millesime du cadastre au millesime courant. `--tables-cible` (obligatoire) donne la liste des tables du schema cible, une par ligne (un export CSV d'une colonne depuis pgAdmin convient) : une couche dont la table n'y figure pas est laissee intacte (`table_absente_cible`). Un projet qui lit deja plusieurs schemas d'un meme regroupement (les anciens et le nouveau) est laisse intact pour cette operation (`projet_multi_schemas`) : il compare sans doute des millesimes.
- `--retirer-identifiants ROLE` (repetable) : supprime `user=` et `password=` des couches connectees avec ce role. QGIS utilise alors l'utilisateur du service, ou demande l'identifiant a l'ouverture.

```
python edit_qgis_datasources.py <racine> --schema ancien=nouveau --tables-cible tables.txt [--apply]
python edit_qgis_datasources.py --liste panel.txt --retirer-identifiants generique --backup-dir DOSSIER [--apply]
python edit_qgis_datasources.py --conn "service=prod" [--schema-projets S] [--projet NOM] --schema ancien=nouveau --tables-cible tables.txt [--apply]
```

Liste des tables du schema cible, avec psql :

```
psql "service=prod" -X -t -A -c "select table_name from information_schema.tables where table_schema = 'nouveau'" -o tables.txt
```

Sauvegardes dans `<racine>/_backup_edit_sources/<horodatage>` (ou `--backup-dir`), ou dans `<schema>.qgis_projects_bak` pour les projets en base. Journal : `journal_edit_sources.csv`.

## Tables de correspondance

Tables qui decrivent les deplacements et renommages de tables et de colonnes d'une base PostgreSQL, et ce que doit lire chaque couche QGIS selon le profil de son projet : [docs/format-correspondance.md](docs/format-correspondance.md). Creation : [sql/correspondance.sql](sql/correspondance.sql).

## Points communs

- **Simulation par defaut.** Rien n'est ecrit sans `--apply`.
- **Sauvegarde systematique.** Avant toute ecriture, l'original est copie dans un dossier horodate (`_backup_pgservice`, `_backup_switch_service`, `_backup_edit_sources` ou `_backup_repointage`), ou dans `<schema>.qgis_projects_bak` pour les projets en base.
- **Ecriture atomique.** Passage par un fichier temporaire puis remplacement, pour ne jamais laisser un projet tronque si l'ecriture est interrompue (utile sur un partage reseau).
- **Journal CSV.** Chaque execution produit un journal detaille couche par couche (statut, avant/apres, mot de passe masque).
- **Perimetre au choix.** Un dossier entier parcouru recursivement, ou une liste explicite de projets (`--liste`, un chemin par ligne) pour cibler un panel de test.
- **XML preserve fidelement.** Usage de `lxml` plutot que `xml.etree.ElementTree`, pour ne pas perdre les commentaires et instructions de traitement du fichier projet d'origine.

## Prerequis

```
pip install lxml
```

Pour `convert_qgis_pgservice_db.py`, `edit_qgis_datasources.py` en mode base et `repoint_qgis.py`, en plus : `pip install "psycopg[binary]"` (ou `psycopg2` s'il est deja installe).

Tests : `pip install pytest`, puis `python -m pytest tests`.

Python 3.10 ou plus (usage de `X | None` dans les annotations de type).

## Licence

MIT, voir [LICENSE](LICENSE).

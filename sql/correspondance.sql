-- Tables de correspondance : ce que deviennent les tables, vues et colonnes d'une base,
-- et ce que doit lire chaque couche QGIS selon le profil du projet.
-- Format decrit dans docs/format-correspondance.md.
--
-- Rejouable : ne cree que ce qui manque, ne supprime rien.
-- Pour un autre nom de schema, remplacer reorga_cfg dans les deux lignes ci-dessous.

create schema if not exists reorga_cfg;
set search_path = reorga_cfg;

-- Profils d'acces des projets QGIS
create table if not exists profil (
    id          integer generated always as identity primary key,
    nom         text not null unique check (nom ~ '^[a-z][a-z0-9_]*$'),
    description text
);

-- Une ligne par table ou vue actuelle
create table if not exists relation (
    id             integer generated always as identity primary key,
    lot            text,
    ancien_schema  text not null,
    ancienne_table text not null,
    nouveau_schema text,
    nouvelle_table text,
    action         text not null default 'repointer' check (action in ('repointer', 'signaler')),
    commentaire    text,
    unique (ancien_schema, ancienne_table),
    check (action = 'signaler' or (nouveau_schema is not null and nouvelle_table is not null))
);
-- Avancement : ajoute aussi aux tables creees avec une version precedente du script.
alter table relation add column if not exists etat text not null default 'a_faire'
    check (etat in ('a_faire', 'applique', 'termine'));
alter table relation add column if not exists etat_le timestamptz;
alter table relation add column if not exists description text;

-- Ce que lit une couche, selon le profil du projet (profil vide : cible par defaut)
create table if not exists cible (
    id             integer generated always as identity primary key,
    relation_id    integer not null references relation (id) on delete cascade,
    profil_id      integer references profil (id),
    nouveau_schema text not null,
    nouvelle_table text not null,
    cle            text,
    type_geom      text,
    srid           integer check (srid > 0)
);
create unique index if not exists cible_relation_profil_uq
    on cible (relation_id, coalesce(profil_id, 0));

-- Colonnes renommees ou absentes de la cible (profil vide : toutes les cibles)
create table if not exists colonne (
    id               integer generated always as identity primary key,
    relation_id      integer not null references relation (id) on delete cascade,
    profil_id        integer references profil (id),
    ancienne_colonne text not null,
    nouvelle_colonne text
);
create unique index if not exists colonne_relation_profil_ancienne_uq
    on colonne (relation_id, coalesce(profil_id, 0), ancienne_colonne);
create unique index if not exists colonne_relation_profil_nouvelle_uq
    on colonne (relation_id, coalesce(profil_id, 0), nouvelle_colonne)
    where nouvelle_colonne is not null;

-- Profil de chaque projet : la premiere regle qui correspond, dans l'ordre
create table if not exists projet_profil (
    id          integer generated always as identity primary key,
    ordre       integer not null unique,
    motif       text not null,
    profil_id   integer not null references profil (id),
    commentaire text
);

-- Commentaire pose sur le schema courant : le nom n'est ecrit qu'en tete du script.
do $commentaire$
begin
    execute format('comment on schema %I is %L', current_schema(),
        'Correspondance entre les anciens et les nouveaux noms des tables, vues et colonnes, pour la reorganisation de la base et le repointage des projets QGIS.');
end
$commentaire$;

comment on table profil is 'Profils d''acces des projets QGIS (saisie, consultation, acces aux donnees personnelles...). Le profil d''un projet decide de la cible de ses couches.';
comment on column profil.nom is 'Nom court, en minuscules, chiffres et _.';

comment on table relation is 'Une ligne par table ou vue actuelle : son nouvel emplacement physique et ce qu''on fait des couches qui la chargent.';
comment on column relation.lot is 'Regroupement libre (cas d''usage, etape) pour traiter des relations separement.';
comment on column relation.ancien_schema is 'Schema actuel, ecrit exactement comme dans la base, sans guillemets.';
comment on column relation.ancienne_table is 'Table ou vue actuelle, ecrite exactement comme dans la base, sans guillemets.';
comment on column relation.nouveau_schema is 'Schema de destination de la relation. Cible par defaut des couches si aucune ligne de cible ne s''applique.';
comment on column relation.nouvelle_table is 'Nom de destination de la relation.';
comment on column relation.action is 'repointer : les couches sont reecrites vers leur cible. signaler : les couches ne sont pas modifiees, elles sont listees (relation supprimee ou archivee).';
comment on column relation.etat is 'a_faire : la base n''a pas change. applique : relation deplacee, vue de transition a l''ancien nom. termine : vue de transition retiree. Mis a jour par les scripts generes (appliquer, annuler, fin_transition), ou a la main pour une relation traitee autrement.';
comment on column relation.etat_le is 'Date du dernier changement d''etat.';
comment on column relation.commentaire is 'Note de travail (point a verifier, decision a prendre). N''est pas reporte dans la base.';
comment on column relation.description is 'Commentaire de la relation a son nouvel emplacement (COMMENT ON) : ce qu''elle contient, d''ou elle vient. Vide : le commentaire actuel est garde.';

comment on table cible is 'Relation que lit une couche selon le profil de son projet, quand ce n''est pas le nouvel emplacement physique (vue de consultation, vue sans donnees personnelles...).';
comment on column cible.profil_id is 'Profil concerne. Vide : cible par defaut, pour les projets dont le profil n''a pas de ligne.';
comment on column cible.cle is 'Colonne cle de la cible (key= de la source QGIS). Obligatoire pour une vue. Vide : la cle actuelle de la couche est gardee, renommee si une ligne de colonne la concerne.';
comment on column cible.type_geom is 'Type de geometrie de la cible quand il change (MultiPolygon, Point...). Vide : inchange.';
comment on column cible.srid is 'SRID de la cible quand il change. Vide : inchange.';

comment on table colonne is 'Colonnes renommees ou absentes dans la cible. Une ligne avec un profil remplace, pour ce profil, la ligne sans profil de la meme colonne.';
comment on column colonne.profil_id is 'Profil concerne. Vide : vaut pour toutes les cibles.';
comment on column colonne.nouvelle_colonne is 'Nom dans la cible. Vide : la colonne n''existe pas dans la cible, les couches qui l''utilisent sont signalees.';

comment on table projet_profil is 'Regles qui donnent son profil a chaque projet QGIS. La premiere regle qui correspond s''applique. Sans regle, le projet n''a pas de profil et ses couches vont vers les cibles par defaut.';
comment on column projet_profil.ordre is 'Ordre d''examen des regles, du plus petit au plus grand.';
comment on column projet_profil.motif is 'Chemin du projet avec jokers (* et ?), sans distinction de casse, separateurs /. Projet stocke en base : pg:<schema>/<nom>.';

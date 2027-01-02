# Médias non conformes

Analyse un dossier de vidéos et signale les fichiers qui enfreignent les critères choisis.

## Lancement

Double-cliquer sur `Lancer.bat` (installe les dépendances la première fois).

Requis : Python 3.10+, `ffprobe` (FFmpeg) dans le PATH. MKVToolNix est facultatif : il permet de
distinguer les langues régionales des MKV (fr-FR / fr-CA).

## Exécutable

`Compiler.bat` crée `dist\MediaNonConforme.exe`, utilisable sans Python. FFmpeg (et MKVToolNix pour les corrections)
restent à installer sur le PC. À relancer après chaque modification du code.

Sur GitHub, les tests tournent à chaque push. Pousser un tag publie une version avec l'exécutable :

```
git tag v1.0.0
git push origin v1.0.0
```

## Fonctionnement

- Les médias sont enregistrés dans `%LOCALAPPDATA%\MediaNonConforme\medias.sqlite` et réaffichés à l'ouverture.
- Un nouveau scan ne lit que les fichiers nouveaux ou modifiés (taille ou date) et retire ceux qui ont disparu.
  « Tout relire » force la lecture complète.
- Changer un critère recalcule les résultats immédiatement, sans scan.
- La liste indique la taille et la date de modification de chaque fichier ; cliquer sur un en-tête trie la liste
  (nombre de problèmes, taille et date : du plus grand au plus petit au premier clic).
- Le filtre **Toutes les dates** ne garde que les fichiers modifiés depuis 24 h, 7, 30 ou 90 jours, d'après la date du
  fichier. « Non conformes nouveaux ou modifiés » se limite, lui, à ce que le dernier scan a trouvé de changé.
- Le filtre **Aucun script** applique un script Python (voir plus bas).
- Les filtres (affichage, critère, tags, recherche, script) et le tri sont conservés d'une ouverture à l'autre.
- Le filtre **Toutes les vidéos** ne garde que les vidéos entrelacées, progressives ou de balayage inconnu. Un fichier à
  plusieurs vidéos apparaît dès que l'une d'elles correspond. Le critère « Vidéo entrelacée » (désactivé au départ) les
  signale comme problème, et « Balayage » est disponible dans les critères personnalisés sur une piste vidéo.
- Le balayage est celui que le fichier déclare : une vidéo mal étiquetée (images progressives marquées entrelacées, ou
  l'inverse) n'est pas détectée.
- L'export (HTML ou CSV) contient les problèmes affichés, filtres compris.

### Bibliothèques

La liste en haut à gauche passe d'un dossier déjà scanné à un autre, sans rescanner.

- Un dossier scanné y est ajouté automatiquement, sauf s'il est à l'intérieur d'une bibliothèque existante.
- **Toutes les bibliothèques** les affiche ensemble ; **Scanner** les met alors toutes à jour. Un dossier inaccessible
  est signalé et ce qu'on en connaît est conservé.
- **Gérer les bibliothèques…** : ajouter, renommer, retirer. Retirer une bibliothèque ne touche pas aux fichiers.
- Entrée dans le champ du dossier affiche ce qui est connu, et ne lance un scan que si rien ne l'est.
- Un fichier déjà lu sous un autre chemin (même nom, taille et date) n'est pas relu : on peut déplacer un dossier ou
  changer de lecteur réseau.

### Filtrer avec un script Python

Liste **Aucun script** → **Gérer les scripts…**. Le script définit `garder(media)`, appelée pour chaque fichier : `True`
l'affiche, `False` le masque. L'aide à droite de l'éditeur liste les informations disponibles.

```python
def garder(media):      # au moins deux audios français, dont un en 7.1
    fr = [p for p in media["tracks"] if p["type"] == "audio" and p["lang"].startswith("fr")]
    return len(fr) > 1 and any(p["channels"] >= 8 for p in fr)
```

- **Tester** donne le nombre de fichiers gardés, les erreurs et ce qu'affiche `print()`, sans rien changer à la liste.
- Le script s'ajoute aux autres filtres, et est relancé seul quand les fichiers ou les critères changent.
- `medias` contient tous les fichiers affichables, pour les comparer entre eux (doublons, par exemple).
- Il travaille sur une copie des informations du dernier scan : modifier `media` ne modifie pas le fichier.
- Un fichier sur lequel le script échoue est masqué et compté en bas de la fenêtre.
- Il s'exécute dans un processus séparé, arrêté au bout de 60 secondes, mais avec les droits de l'utilisateur : ne coller
  que du code que l'on comprend.
- Dans l'exécutable, seuls les modules courants de Python sont disponibles (`re`, `datetime`, `collections`,
  `statistics`…), pas ceux installés avec pip.

## Ignorer un problème

Lien **Ignorer** à côté du problème dans le panneau de détails, ou bouton **Ignorer** (aussi au clic droit) pour
plusieurs fichiers à la fois.

- L'affichage **Problèmes ignorés** liste les fichiers concernés ; le filtre de critère voisin permet de n'en garder
  qu'un. **Ne plus ignorer** rétablit le problème.
- C'est le critère entier qui est ignoré sur ce fichier, y compris si le détail change ensuite.
- Le choix est lié au chemin du fichier. Il suit un renommage fait dans ce logiciel, pas un renommage fait ailleurs
  (par Radarr, par exemple).
- La correction par lot ne tient pas compte des problèmes ignorés : elle suit les options cochées et l'aperçu.
- Enregistré dans `%LOCALAPPDATA%\MediaNonConforme\ignores.json`.

## Langues

Les champs de langue proposent les langues par code ou par nom (« fran » → `fr`, `fr-FR`, `fr-CA`…).
Un code inexistant, ou l'effacement d'une langue, est refusé dans les corrections. Le critère
« Langue inconnue » signale les codes invalides déjà présents dans les fichiers.

## Écouter une piste audio

Double-cliquer sur une piste audio (ou **Écouter l'audio…**, aussi présent dans la correction). La lecture commence
à 10 % du film ; changer de piste garde la position. Le son multicanal est converti en stéréo.

## Lire les sous-titres

Double-cliquer sur une piste de sous-titres (ou **Voir les sous-titres…**, aussi présent dans la correction).
Deux pistes peuvent être comparées côte à côte. Formats texte (SRT, ASS, mov_text…) et images PGS ;
VobSub et DVB ne sont pas affichables.

## Radarr / Sonarr

**Radarr / Sonarr…** : ajouter une ou plusieurs connexions (adresse + clé API ; Sonarr 4 minimum). La synchronisation
se fait à l'enregistrement puis après chaque scan ; elle ne fait que lire.

- La release est celle de l'historique (prise liée au dernier import du fichier), sinon le nom d'origine (`sceneName`).
  Si Radarr a réenregistré le fichier depuis (renommage, conversion, déplacement), c'est celle du dernier import du
  film dans la même qualité ; elle est alors annoncée comme « probable ».
- La date affichée avec la release est celle où Radarr/Sonarr a lancé le téléchargement (heure du PC), ou celle de
  l'import s'il a été fait à la main.
- Le panneau de détails et le menu du clic droit ouvrent la fiche du film ou de la série dans Radarr/Sonarr.
- Le lien vers la fiche du torrent sur le tracker est dans le panneau de détails et le menu du clic droit. C'est celui
  de la release d'où vient le fichier actuel, pas d'un téléchargement plus récent jamais importé. Il faut que cette
  release soit dans l'historique et que le tracker ait fourni l'adresse.
- Ses custom formats sont calculés par Radarr/Sonarr. Seuls ceux cochés « Include Custom Format when Renaming » et
  retenus par le jeton `{Custom Formats}` du format de nommage sont attendus dans le nom.
- Le profil de qualité du film ou de la série est pris en compte : un custom format à score 0 dans ce profil est
  ignoré, présent ou absent du nom (Radarr écrit tous les formats détectés, quel que soit le profil).
  Un score négatif compte comme appliqué.
- La colonne « Tags » affiche les tags du film ou de la série. Le bouton **Tags** filtre : au moins un des tags
  inclus (✓), et aucun des tags exclus (✕).
- **Modifier les tags…** ajoute, retire ou crée des tags dans Radarr/Sonarr, sur tous les fichiers affichés (donc
  filtrés par critère, tag ou recherche) ou sur la sélection. Case cochée : tag partout ; décochée : nulle part ;
  grisée : inchangé. Seuls les tags sont touchés. Un tag de série vaut pour toute la série. Renommer ou supprimer un tag se fait dans Radarr/Sonarr.
- **Renommer…** (bouton, ou **Renommer via Radarr/Sonarr…** au clic droit) fait renommer les fichiers sélectionnés par Radarr/Sonarr, selon son
  format de nommage, après un aperçu. Radarr calcule les custom formats à partir de ce qu'il sait du fichier, pas
  toujours de la release d'origine : la dernière colonne indique ceux que le nom perdrait, et ces fichiers ne sont pas
  cochés d'office. Le renommage doit être activé dans Radarr/Sonarr, et le fichier connu sous son nom actuel.
- Les fichiers sont associés par leur nom, les dossiers parents départageant les homonymes : les chemins Docker/NAS
  peuvent différer. À défaut, un film est associé par le nom de son dossier, même si Radarr le croit sans fichier.
  Le critère « Radarr à actualiser » liste ces cas. Un doublon dont l'autre exemplaire est suivi reste « non suivi ».
- La clé API est enregistrée en clair dans `%LOCALAPPDATA%\MediaNonConforme\config.json`.

## Corriger

Sélectionner un ou plusieurs fichiers puis **Corriger…**. Rien n'est écrit avant validation de l'aperçu.

- Un fichier : nom, langue, titre et flags de chaque piste, suppression de pistes. À côté du codec : canaux, débit et
  taille approximative des audios, nombre de lignes des sous-titres.
- **Ajouter un sous-titre…** (un seul fichier) : intègre des SRT, ASS, SSA, VTT ou SUP externes au MKV.
  Langue et flags sont déduits du nom (`Film.fr.forced.srt`), l'encodage est détecté, le fichier source est conservé.
- Plusieurs fichiers : nettoyage du nom, langue des pistes sans langue, VFF/VFQ, flags, piste par défaut.
- Le renommage marche pour tous les formats (les `.srt`, `.nfo`… du même nom suivent).
  Les pistes ne sont modifiables que pour les MKV, avec MKVToolNix.
- **MP4, M4V, MOV** : cocher « Convertir en MKV » (un fichier ou par lot) pour pouvoir corriger leurs pistes. Rien n'est
  réencodé ; chapitres, pochette et sous-titres suivent (les sous-titres MP4 deviennent du SRT). Le MKV est relu et
  comparé avant de remplacer l'original, gardé en `.mp4.bak` par défaut.
- Seul l'ajout ou la suppression de pistes réécrit le fichier ; l'original est gardé en `.bak` par défaut.
- Fichier lié (hardlink) : toute modification de piste se fait sur une copie qui remplace le fichier de la
  médiathèque. Le lien est rompu, l'autre fichier (torrent) reste intact. Une case permet de les ignorer.
- Partage réseau (Samba…) : les hardlinks y sont souvent invisibles. Par défaut, toute modification de piste passe
  donc par une copie. Décocher la case si les fichiers ne sont pas liés : la modification est alors immédiate.
- Pendant une correction, **Corriger…** reste utilisable : la suivante attend son tour. Le bouton « N en attente », en
  bas, permet d'en retirer. **Arrêter** interrompt la correction en cours et vide la file.
- Historique : `%LOCALAPPDATA%\MediaNonConforme\corrections.jsonl`.

### Règles de correction

Bouton **Règles de correction…** (sous les critères) ou **Gérer les règles…** dans la fenêtre de correction. Une règle
s'écrit « si une piste remplit ces conditions, alors faire ceci ».

- **Corriger…** applique les règles cochées et préremplit la fenêtre ; les cases proposées sont surlignées. On peut
  changer n'importe quelle case : une saisie à la main l'emporte sur les règles.
- Les règles cochées dans la fenêtre le restent pour les corrections suivantes (**Tout cocher** les active toutes). Les
  options de la correction par lot sont reprises aussi, telles qu'à la dernière correction lancée.
- Conditions : titre, langue, codec, flags, canaux, nombre de lignes d'un sous-titre (ou % de la plus longue de même
  langue), nombre de pistes de même langue et rang parmi elles.
- Actions : langue, titre (`{langue}`, `{code}`, `{codec}`, `{canaux}`, `{lignes}`, `{titre}` sont remplacés), texte à
  retirer du titre, flags, seule piste par défaut, suppression. La dernière piste audio n'est jamais supprimée.
- Les règles s'appliquent de haut en bas, chacune sur le résultat des précédentes. Des exemples désactivés sont fournis.
- Le nombre de lignes vient des statistiques de mkvmerge. Il est lu à l'ouverture pour les fichiers déjà scannés ; s'il
  manque dans le fichier, **Compter les lignes** le calcule en lisant tout le fichier (un fichier à la fois).
  Il est approximatif pour les PGS. Dans un critère personnalisé, il faut d'abord « Tout relire ».
- Le titre des pistes d'un MP4 n'est pas lu : une règle sur le titre l'y croit vide.

Extensions analysées : voir `MEDIA_EXTS` dans `medianc/probe.py`.

## Ajouter un critère intégré

Écrire une fonction `(media, params) -> liste de détails` et l'ajouter à `BUILTIN` dans `medianc/rules.py`.

## Tests

    .venv\Scripts\python -m unittest discover tests

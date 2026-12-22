# Bible audio — Christ au Centre

Génération des voix enregistrées de la Bible audio du site [christaucentre.com](https://www.christaucentre.com) en anglais, espagnol, portugais, allemand et italien. La Bible audio française n'est pas traitée ici.

- **Textes** : les Bibles du site, extraites d'eBible.org, jamais modifiées (`textes/`).
- **Voix** : deux par langue, une masculine et une féminine (`config/voix.json`), synthétisées avec Piper ou Kokoro.
- **Fichiers** : un fichier AAC 28 kbit/s mono par verset et par voix, envoyé dans le compartiment Cloudflare R2 dédié christaucentre-audio-international (juridiction UE).
- **Garde-fous** : lancement manuel avec confirmation, aucun fichier audio supprimé ni remplacé, plafond de stockage gratuit contrôlé, français refusé.

## Utilisation (administrateurs)

Actions › « Bible audio – génération » › Run workflow :

1. `plan` : estimation des tâches et du temps, sans écriture.
2. `generer` avec `GENERER` : génération en parallèle, puis index des durées et contrôle.
3. `indexer` ou `verifier` : reprise de l'index ou contrôle seul.

Essai local : `python generateur/generer.py --mode generer --langue es --voix davefx --livres OBA` (sans `--envoyer`, rien n'est envoyé).

Licences : code sous licence MIT (`LICENSE`) ; textes et voix : `LICENCES-CONTENUS.md`.

# Sécurité

- Ce dépôt ne contient ni le code du site christaucentre.com, ni ses données, ni aucun secret.
- Les accès à Cloudflare R2 sont des secrets chiffrés de l'environnement GitHub « audio » : ils ne sont jamais écrits dans le code ni affichés dans les journaux, et ne sont pas transmis aux copies (forks) ni aux propositions de modification.
- Le jeton R2 est dédié à ce dépôt : lecture et écriture d'objets dans le seul compartiment christaucentre-audio-international, révocable à tout moment sans effet sur le site.
- Le workflow ne se lance qu'à la main, par un administrateur, avec la confirmation « GENERER ».
- Signaler un problème : contact@christaucentre.com (ne pas ouvrir de ticket public pour une faille).

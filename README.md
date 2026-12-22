# ohm-data

Fichier commun de l'appli Android **Ohm** (Gis Innov Limited).

Chaque heure, une tâche GitHub Actions lance `make_feed.py`. Le programme récupère chez Energy-Charts les données
des 31 pays de l'appli (production, part renouvelable, prix CC BY d'aujourd'hui et de demain) en respectant
les limites d'appels, puis publie un seul fichier sur GitHub Pages :
<https://myfrenchllc.github.io/ohm-data/ohm.json>.

L'appli télécharge ce fichier (~80 Ko compressé) au lieu de faire ~120 appels limités à 2 par minute :
la carte se remplit en une seconde. Si le fichier manque ou est trop vieux, l'appli interroge
Energy-Charts directement, comme avant.

Format : `{"v":1, "t":"<heure UTC>", "r": {"<chemin de l'API>": {"t":"<heure de l'appel>", "b": <réponse JSON ou null>}}}`.

Données : Energy-Charts.info (Fraunhofer ISE), CC BY 4.0. Prix : Bundesnetzagentur | SMARD.de, CC BY 4.0.
Aucune donnée personnelle n'est collectée ni enregistrée.

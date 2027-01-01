"""English by default, French when Windows is in French.

`_("English")` looks the French up in FR. The engine keeps its own messages:
`say()` recognises them by their template and puts them in the person's language.
"""
from __future__ import annotations

import os
import re
import sys


def _system_is_french() -> bool:
    forced = os.environ.get("XWIPE_LANG")
    if forced:
        return forced.lower().startswith("fr")
    if sys.platform != "win32":
        return False
    import ctypes
    return ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x0C


FRENCH = _system_is_french()


def _(text: str) -> str:
    return FR[text] if FRENCH else text


def num(n: int) -> str:
    return "{:,}".format(n).replace(",", "\u202f" if FRENCH else ",")


def count(n: int, one: str, many: str) -> str:
    """"1 tweet", "1,204 tweets". French also takes the singular for 0."""
    return "%s %s" % (num(n), one if n == 1 or (FRENCH and n == 0) else many)


FR = {
    # --- simple screen
    "Erase your own posts from X, for good.":
        "Efface tes propres publications de X, pour de bon.",
    "Sign in to X to start": "Connecte-toi à X pour commencer",
    "A separate browser window opens on x.com. Sign in there as usual: it closes by "
    "itself once you are in.\n\nXWipe never sees your password, does not touch your usual "
    "browser, and talks to x.com only.":
        "Une fenêtre de navigateur à part s'ouvre sur x.com. Connecte-toi comme d'habitude : "
        "elle se ferme toute seule ensuite.\n\nXWipe ne voit jamais ton mot de passe, ne "
        "touche pas à ton navigateur habituel et ne parle qu'à x.com.",
    "Sign in to X": "Se connecter à X",
    "Paste cookies instead": "Coller des cookies à la place",
    "Add account": "Ajouter un compte",
    "Sign out": "Se déconnecter",
    "What to erase": "Quoi effacer",
    "Tweets": "Tweets",
    "Replies": "Réponses",
    "Retweets": "Retweets",
    "Likes": "J'aime",
    "Private messages": "Messages privés",
    "Erased for you only: the other person keeps their copy.":
        "Effacés pour toi seulement : ton correspondant garde sa copie.",
    "Out of reach, so left alone: %s.": "Hors de portée, donc laissés en place : %s.",
    "encrypted conversation": "conversation chiffrée",
    "encrypted conversations": "conversations chiffrées",
    "empty conversation": "conversation vide",
    "empty conversations": "conversations vides",
    "group (XWipe never leaves one)": "groupe (XWipe n'en quitte jamais)",
    "groups (XWipe never leaves one)": "groupes (XWipe n'en quitte jamais)",
    "not read yet": "pas encore lu",
    "Nothing to erase": "Rien à effacer",
    "Erase %s": "Effacer %s",
    "item": "élément",
    "items": "éléments",
    "Count again": "Recompter",
    "Repeat automatically": "Recommencer automatiquement",
    "Every 10 minutes (private messages)": "Toutes les 10 minutes (messages privés)",
    "Every hour": "Toutes les heures",
    "Every day": "Tous les jours",
    "Every week": "Toutes les semaines",
    "Erases new items by itself while this PC is on and you are logged in.":
        "Efface les nouveautés tout seul quand ce PC est allumé et ta session ouverte.",
    "On for: %s. To change that, untick, then tick again.":
        "Actif pour : %s. Pour changer, décoche puis recoche.",
    "Posts are still checked once an hour.": "Les publications restent vérifiées une fois par heure.",
    "Last run %s: %s erased.": "Dernier passage %s : %s effacé(s).",
    "Last run %s: not finished, it will try again at the next turn.":
        "Dernier passage %s : pas terminé, il reprendra au prochain tour.",
    "Choose one by one": "Choisir un par un",
    "Disappearing messages": "Messages éphémères",
    "Stop": "Arrêter",
    # --- automatic erasing
    "Repeat automatically?": "Recommencer automatiquement ?",
    "Every new tweet you post will be erased, without asking you again.\n\n"
    "What is erased: %s.\nHow often: %s.\n\n"
    "It runs in the background, without a window, until you untick the box.\n\nTurn it on?":
        "Chaque nouveau tweet que tu publies sera effacé, sans te redemander.\n\n"
        "Ce qui est effacé : %s.\nRythme : %s.\n\n"
        "Ça tourne en fond, sans fenêtre, jusqu'à ce que tu décoches la case.\n\nActiver ?",
    "Every new item of these kinds will be erased, without asking you again.\n\n"
    "What is erased: %s.\nHow often: %s.\n\n"
    "It runs in the background, without a window, until you untick the box.\n\nTurn it on?":
        "Chaque nouvel élément de ces types sera effacé, sans te redemander.\n\n"
        "Ce qui est effacé : %s.\nRythme : %s.\n\n"
        "Ça tourne en fond, sans fenêtre, jusqu'à ce que tu décoches la case.\n\nActiver ?",
    "Automatic erasing is on.": "L'effacement automatique est activé.",
    "Automatic erasing is off.": "L'effacement automatique est désactivé.",
    "X signed you out, so automatic erasing has stopped. Open XWipe and sign in again.":
        "X t'a déconnecté, l'effacement automatique s'est donc arrêté. Ouvre XWipe et "
        "reconnecte-toi.",
    "Automatic erasing has stopped because X signed you out. Sign in again, then turn it back on.":
        "L'effacement automatique s'est arrêté car X t'a déconnecté. Reconnecte-toi, puis "
        "réactive-le.",
    "XWipe is already erasing this account. Try again when it is done.":
        "XWipe est déjà en train d'effacer ce compte. Réessaie quand il aura fini.",
    "Windows refused to schedule the task. Nothing will run by itself.":
        "Windows a refusé de programmer la tâche. Rien ne se lancera tout seul.",
    "Windows refused to remove the task. Open Task Scheduler and delete %s yourself.":
        "Windows a refusé de retirer la tâche. Ouvre le Planificateur de tâches et supprime "
        "%s toi-même.",
    # --- disappearing messages help
    "X Chat can erase messages on both sides by itself. XWipe cannot turn this on for you: "
    "it is set in X, one conversation at a time.":
        "X Chat sait effacer les messages tout seul, des deux côtés. XWipe ne peut pas l'activer "
        "à ta place : ça se règle dans X, une conversation à la fois.",
    "Open the conversation in X Chat.": "Ouvre la conversation dans X Chat.",
    "Open the conversation info screen (the name at the top).":
        "Ouvre l'écran d'infos de la conversation (le nom en haut).",
    "Tap \"Disappearing messages\" and pick one of the durations X offers.":
        "Touche « Disappearing messages » et choisis une des durées proposées par X.",
    "It applies to new messages, for everyone in the conversation. Messages already sent "
    "stay. XWipe never asks for your X Chat passcode: do not type it anywhere but in X.":
        "Ça vaut pour les nouveaux messages, pour tous les participants. Les messages déjà "
        "envoyés restent. XWipe ne demande jamais ton code X Chat : ne le tape que dans X.",
    "Open X Chat": "Ouvrir X Chat",
    "X's help page": "Page d'aide de X",
    "Close": "Fermer",
    # --- sign-in
    "Sign in to X in the window that just opened. Waiting...":
        "Connecte-toi à X dans la fenêtre qui vient de s'ouvrir. J'attends...",
    "Checking the session with X...": "Vérification de la session auprès de X...",
    "The browser did not start. Try again, or paste your cookies instead.":
        "Le navigateur n'a pas démarré. Réessaie, ou colle tes cookies à la place.",
    "Sign-in cancelled.": "Connexion annulée.",
    "The sign-in window was closed before you were signed in.":
        "La fenêtre de connexion a été fermée avant que tu sois connecté.",
    "No sign-in after 10 minutes. Try again.": "Pas de connexion après 10 minutes. Réessaie.",
    "Neither Chrome nor Edge was found. Paste your cookies instead.":
        "Ni Chrome ni Edge n'ont été trouvés. Colle tes cookies à la place.",
    # --- detailed screen
    "← Back": "← Retour",
    "  tick exactly what to erase": "  coche exactement ce qu'il faut effacer",
    "ACCOUNT": "COMPTE",
    "+  Import": "+  Importer",
    "Remove": "Retirer",
    "Erase backups": "Effacer les sauvegardes",
    "⟳  Read the account": "⟳  Lire le compte",
    "SHOW": "AFFICHER",
    "Untick all": "Tout décocher",
    "Tick all (view)": "Tout cocher (vue)",
    "TYPE": "TYPE",
    "DATE": "DATE",
    "CONTENT": "CONTENU",
    "ACTIVITY": "ACTIVITÉ",
    "Erase the selection": "Effacer la sélection",
    "Erase the selection (%s)": "Effacer la sélection (%s)",
    "%s shown / %s  |  %s selected": "%s affichés / %s  |  %s sélectionnés",
    "Tweet": "Tweet",
    "Reply": "Réponse",
    "Retweet": "Retweet",
    "Like": "J'aime",
    "tweet": "tweet",
    "tweets": "tweets",
    "reply": "réponse",
    "replies": "réponses",
    "retweet": "retweet",
    "retweets": "retweets",
    "like": "j'aime",
    "likes": "j'aime",
    "private conversation": "conversation privée",
    "private conversations": "conversations privées",
    "Nothing for this filter": "Rien pour ce filtre",
    "Tick a type next to SHOW to see more.": "Coche un type dans AFFICHER pour en voir plus.",
    "Account ready to be read": "Compte prêt à lire",
    "Click Read the account to load tweets, replies, retweets and likes.":
        "Clique Lire le compte pour charger tweets, réponses, retweets et j'aime.",
    "No account": "Aucun compte",
    "Go back and sign in to X to start.": "Reviens en arrière et connecte-toi à X pour commencer.",
    "Ready.": "Prêt.",
    "Account @%s ready.": "Compte @%s prêt.",
    "Account @%s added.": "Compte @%s ajouté.",
    "Account removed from XWipe.": "Compte retiré de XWipe.",
    "Remove the account": "Retirer le compte",
    "Remove @%s from XWipe?\n\nThis erases its session from this PC and turns off automatic "
    "erasing. Your X account is not touched.":
        "Retirer @%s de XWipe ?\n\nCela efface sa session de ce PC et coupe l'effacement "
        "automatique. Ton compte X n'est pas touché.",
    "Erase local backups": "Effacer les sauvegardes locales",
    "Erase the local backups of @%s?\n\nXWipe overwrites, then deletes the copies it kept on "
    "this PC (they hold the text of what was read). Your X account is not touched.\n\nOn an "
    "SSD, this is not guaranteed at hardware level.":
        "Effacer les sauvegardes locales de @%s ?\n\nXWipe écrase puis supprime les copies "
        "gardées sur ce PC (elles contiennent le texte de ce qui a été lu). Ton compte X n'est "
        "pas touché.\n\nSur un SSD, ce n'est pas garanti au niveau matériel.",
    "Erasing local backups...": "Effacement des sauvegardes locales...",
    "Local backups erased: %d.": "Sauvegardes locales effacées : %d.",
    # --- work in progress and result
    "Reading the account...": "Lecture du compte...",
    "Reading... %s found": "Lecture... %s trouvés",
    "Reading private messages...": "Lecture des messages privés...",
    "Erasing private messages...": "Effacement des messages privés...",
    "Erasing %s of %s": "Effacement %s sur %s",
    "Checking on X %s of %s": "Vérification sur X %s sur %s",
    "Stopping...": "Arrêt demandé...",
    "%s found.": "Trouvé : %s.",
    "Count may be too low: X did not answer to the end. Count again.":
        "Le compte est peut-être trop bas : X n'a pas répondu jusqu'au bout. Recompte.",
    "Private messages could not be read: %s": "Messages privés illisibles : %s",
    "Erase for good?": "Effacer définitivement ?",
    "Erase %s from @%s?\n\n%s\n\nThis is permanent on X: nobody can bring them back. "
    "A copy of what is erased stays on this PC.":
        "Effacer %s de @%s ?\n\n%s\n\nC'est définitif sur X : personne ne pourra les "
        "récupérer. Une copie de ce qui est effacé reste sur ce PC.",
    "Erasing...": "Effacement...",
    "Done": "Terminé",
    "Incomplete": "Incomplet",
    "%s: %s": "%s : %s",
    "%s erased": "%s effacé(s)",
    "%s already gone": "%s déjà parti(s)",
    "%s failed": "%s en échec",
    "%s not confirmed by X": "%s non confirmé(s) par X",
    "%s not processed": "%s non traité(s)",
    "%s erased on your side": "%s effacée(s) de ton côté",
    "%s private conversations still there": "%s conversations privées encore là",
    "%s private conversations not confirmed by X": "%s conversations privées non confirmées par X",
    "Some items are left": "Il reste des éléments",
    "%s\n\nFirst problems:\n%s": "%s\n\nPremiers soucis :\n%s",
    "Session expired": "Session expirée",
    "X ended your session. Sign in again to go on.":
        "X a fermé ta session. Reconnecte-toi pour continuer.",
    "Unexpected error: %s": "Erreur inattendue : %s",
    # --- paste dialog
    "Import an account": "Importer un compte",
    "The backup way, with the EditThisCookie extension":
        "Le chemin de secours, avec l'extension EditThisCookie",
    "go to x.com, signed in to your account,": "va sur x.com en étant connecté à ton compte,",
    "click the EditThisCookie icon, then Export,": "clique l'icône EditThisCookie, puis Exporter,",
    "paste everything here. XWipe finds auth_token and ct0.":
        "colle tout ici en brut. XWipe trouve auth_token et ct0.",
    "Also accepted: the Cookie header copied from the F12 tools, or the two values auth_token "
    "and ct0 one under the other. Nothing is sent elsewhere: XWipe talks to x.com directly and "
    "keeps the cookies encrypted on this PC.":
        "Marchent aussi : l'en-tête Cookie copié depuis les outils F12, ou les deux valeurs "
        "auth_token et ct0 l'une sous l'autre. Rien n'est envoyé ailleurs : XWipe parle à x.com "
        "directement et garde les cookies chiffrés sur ce PC.",
    "Check and import": "Vérifier et importer",
    "Cancel": "Annuler",
}

# What the engine says -> (English, French).
ENGINE = {
    "limite de debit atteinte, pause %d s":
        ("X asked to slow down, waiting %s s", "X demande de ralentir, pause de %s s"),
    "%s: limite de debit persistante":
        ("X keeps asking to slow down. Try again later. (%s)",
         "X demande toujours de ralentir. Réessaie plus tard. (%s)"),
    "auth_token et ct0 sont requis":
        ("auth_token and ct0 are required", "auth_token et ct0 sont requis"),
    "bundle connu perime, recherche du hash courant":
        ("looking for X's current version", "recherche de la version actuelle de X"),
    "impossible de charger le bundle X (main.js). Verifie ta connexion, puis reessaie.":
        ("X could not be loaded. Check your connection, then try again.",
         "Impossible de charger X. Vérifie ta connexion, puis réessaie."),
    "operation %s absente du bundle X (API modifiee ?)":
        ("X changed and XWipe no longer finds %s. Look for a newer XWipe.",
         "X a changé et XWipe ne trouve plus %s. Cherche une version plus récente de XWipe."),
    "impossible d'identifier la session : cookies invalides ou expires":
        ("X does not recognise this session: expired or invalid cookies",
         "X ne reconnaît pas cette session : cookies invalides ou expirés"),
    "un \"RT @\" n'a pas pu etre relu, nature inconnue":
        ("an \"RT @\" could not be read again, kind unknown",
         "un « RT @ » n'a pas pu être relu, nature inconnue"),
    "reseau indisponible: %s": ("no network: %s", "réseau indisponible : %s"),
    "annule pendant la pause de limite de debit": ("stopped", "arrêté"),
    "annule": ("stopped", "arrêté"),
    "session refusee par X (HTTP %d). Les cookies ont expire ou proviennent de deux sessions "
    "differentes.":
        ("X refused the session (HTTP %s): it has expired",
         "X a refusé la session (HTTP %s) : elle a expiré"),
    "operation %s introuvable cote X (404)":
        ("X does not know %s any more (404)", "X ne connaît plus %s (404)"),
    "session refusee par X (HTTP %d) pendant une suppression.":
        ("X refused the session (HTTP %s) while erasing",
         "X a refusé la session (HTTP %s) pendant l'effacement"),
    "%s page %d: page en erreur": ("%s page %s: X answered with an error",
                                   "%s page %s : X a répondu par une erreur"),
    "garde-fou: %d pages sur %s": ("stopped after %s pages of %s", "arrêt après %s pages de %s"),
    "%s: reponse illisible": ("%s: unreadable answer", "%s : réponse illisible"),
    "%s page %d: %s": ("%s page %s: %s", "%s page %s : %s"),
    "%s indisponible: %s": ("%s unavailable: %s", "%s indisponible : %s"),
    "Lecture du compte...": ("Reading the account...", "Lecture du compte..."),
    "Trouve : %d tweets, %d reponses, %d retweets, %d likes":
        ("Found: %s tweets, %s replies, %s retweets, %s likes",
         "Trouvé : %s tweets, %s réponses, %s retweets, %s j'aime"),
    "Sauvegarde locale : %s": ("Local backup: %s", "Sauvegarde locale : %s"),
    "Suppression de %d element(s) choisi(s)":
        ("Erasing the %s chosen items", "Effacement des %s éléments choisis"),
    "Verification de %d element(s)...": ("Checking %s items on X...",
                                         "Vérification de %s éléments sur X..."),
    "Lecture incomplete (%s) : relance pour voir le reste":
        ("Not read to the end (%s): read again to see the rest",
         "Lecture incomplète (%s) : relance pour voir le reste"),
    "suppression refusee par X": ("X refused to erase it", "X a refusé de l'effacer"),
    "Fais d'abord une lecture du compte (l'archive sert de secours).":
        ("Read the account first (the local copy is the backup).",
         "Fais d'abord une lecture du compte (la copie locale sert de secours)."),
    "%d element(s) encore en ligne apres un 200, nouvelle tentative":
        ("%s items still online, trying again", "%s éléments encore en ligne, nouvel essai"),
    "%d element(s) resistent : reessaie plus tard, X peut limiter":
        ("%s items are still there: try again later", "%s éléments résistent : réessaie plus tard"),
    "%d element(s) non verifies, peut-etre encore en ligne : relance":
        ("%s items not confirmed, maybe still online: run again",
         "%s éléments non confirmés, peut-être encore en ligne : relance"),
    "Verifie : tout est bien supprime": ("Checked on X: everything is gone",
                                         "Vérifié sur X : tout est bien effacé"),
    "Arrete a ta demande": ("Stopped as you asked", "Arrêté à ta demande"),
    "retweet sans tweet source, impossible a defaire":
        ("retweet without its source tweet, cannot be undone",
         "retweet sans tweet source, impossible à défaire"),
    "%s : toujours en ligne apres deux tentatives":
        ("%s: still online after two tries", "%s : toujours en ligne après deux essais"),
    "auth_token et ct0 introuvables.\n\nAccepte : l'export JSON d'une extension de cookies, un "
    "en-tete Cookie copie depuis les outils de developpement, ou les deux valeurs collees l'une "
    "sous l'autre.":
        ("auth_token and ct0 not found in this text.", "auth_token et ct0 introuvables dans ce texte."),
    "Colle d'abord tes cookies.": ("Paste your cookies first.", "Colle d'abord tes cookies."),
    "auth_token invalide : attendu ~40 caracteres hexadecimaux, recu %d caracteres.":
        ("Invalid auth_token: about 40 hexadecimal characters expected, got %s.",
         "auth_token invalide : environ 40 caractères hexadécimaux attendus, %s reçus."),
    "ct0 invalide : attendu ~160 caracteres hexadecimaux, recu %d caracteres.":
        ("Invalid ct0: about 160 hexadecimal characters expected, got %s.",
         "ct0 invalide : environ 160 caractères hexadécimaux attendus, %s reçus."),
}


def _pattern(template: str) -> re.Pattern:
    return re.compile(re.escape(template).replace("%s", "(.+?)").replace("%d", r"(\d+)"), re.S)


_PATTERNS = [(_pattern(raw), pair) for raw, pair in ENGINE.items()]


def say(message: str) -> str:
    """An engine message in the person's language. Unknown text comes out unchanged."""
    for pattern, pair in _PATTERNS:
        m = pattern.fullmatch(message)
        if m:
            return pair[FRENCH] % tuple(say(g) for g in m.groups())
    return message

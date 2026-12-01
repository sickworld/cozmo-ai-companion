"""Explicit commands for local capabilities and camera use."""

import re


def enrollment_name_reply(text):
    text = text.strip().lower().strip(" .!?")
    match = re.fullmatch(r"(?:(?:mein )?gesicht (?:als|unter dem namen) |(?:ich (?:bin|heiße) |mein name ist ))?([a-z]+)", text)
    if not match or match.group(1) in {"ja", "nein", "okay", "stopp", "hallo", "danke", "bitte"}:
        return None
    return match.group(1).capitalize()


def capability_command(text):
    text = text.strip().lower().strip(" .!?")
    text = text.replace("geht's", "gehts").replace("geht’s", "gehts")
    text = re.sub(r"^(?:bitte\s+|cozmo\s+|cosmo\s+)", "", text)
    if re.fullmatch(r"(?:wie (?:geht es |gehts |steht es um )?(?:deinem|dein) akku|wie voll ist (?:dein|der) akku|(?:akku|batterie|ladestand)(?: status)?|wie (?:ist|geht es) (?:deinem|dein) akku|wie viel akku hast du)", text):
        return ("battery", None)
    if re.fullmatch(r"(?:was siehst du(?: gerade)?|was kannst du sehen|was ist vor dir|schau(?:e)? (?:dich um|mal) und (?:sag|sage) (?:mir )?was du siehst)", text):
        return ("vision", None)
    if re.fullmatch(r"(?:wer bin ich|erkennst du mich|kennst du mein gesicht|(?:mein )?gesicht scannen|scan(?:n(?:e)?)? (?:mein|das) gesicht)", text):
        return ("identify", None)
    if re.fullmatch(r"(?:vergiss|lösche) mein gesicht", text):
        return ("forget_face", None)
    name = re.fullmatch(r"(?:lern|lerne|erkenne) mein gesicht (?:als|unter dem namen) ([a-z]+)", text)
    if name:
        return ("enroll", name.group(1).capitalize())
    if re.fullmatch(r"(?:lern|lerne) mein gesicht(?: kennen)?", text):
        return ("enroll_help", None)
    if re.fullmatch(r"(?:schau|schaue|guck|gucke) mich an", text):
        return ("look", None)
    if re.fullmatch(r"(?:freu|freue) dich", text):
        return ("happy", None)
    if re.fullmatch(r"(?:sei|schau) neugierig", text):
        return ("curious", None)
    if re.fullmatch(r"(?:bring(?:e)? (?:deine|die) würfel zum leuchten|(?:lass|lasse) (?:deine|die) würfel leuchten)", text):
        return ("cubes_on", None)
    if re.fullmatch(r"(?:mach(?:e)? (?:deine|die) würfel aus|(?:schalte|schalt) (?:deine|die) würfel aus)", text):
        return ("cubes_off", None)
    return (None, None)

# Sourced by the launchers; preserve an explicit device override.
if [ -t 0 ] && [ -z "${COSMOBOT_MIC_DEVICE:-}" ]; then
    cosmobot_mic_choice=$(.venv/bin/python -m cosmobot.audio_select) || exit 1
    export COSMOBOT_MIC_DEVICE="$cosmobot_mic_choice"
fi

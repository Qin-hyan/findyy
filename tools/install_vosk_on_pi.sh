set -eu
cd /home/findy/findy
mkdir -p models/vosk-model-small-cn
if [ -f /tmp/vosk_model.tar.gz ]; then tar -xzf /tmp/vosk_model.tar.gz -C models/vosk-model-small-cn; rm -f /tmp/vosk_model.tar.gz; fi
ls models/vosk-model-small-cn | head -5
grep -q '^voice:' config/findy.pi.yaml || printf '\nvoice:\n  enabled: true\n  vosk_model_dir: models/vosk-model-small-cn\n  input_device: ""\n  tts: desktop\n' >> config/findy.pi.yaml
sed -i 's/^  vosk_model_dir: .*/  vosk_model_dir: models\/vosk-model-small-cn/' config/findy.pi.yaml
grep -n -A4 '^voice:' config/findy.pi.yaml
PW="${SUDO_PW:-}"
echo "$PW" | sudo -S systemctl restart findy
for i in $(seq 1 20); do st=$(systemctl is-active findy || true); [ "$st" = "active" ] && break; sleep 3; done
echo "service=$(systemctl is-active findy || true)"
sleep 3
echo "--- voice status ---"
curl -sS --max-time 10 http://127.0.0.1:8765/api/v2/voice/status || echo FAIL
echo
echo "--- start listening ---"
curl -sS -X POST --max-time 20 http://127.0.0.1:8765/api/v2/voice/start || echo FAIL
# Manage local models and VRAM from Orrery

[日本語](local-inference-controls.md)

Open `GPU / Models` in the Cockpit header, select a machine, and load, switch, or unload a registered model. The panel displays measured GPU memory usage. Change occupancy by switching or unloading models, and configure automatic unloading after 60–3600 idle seconds.

## Behavior

- Select a model and press the load button to prepare it. Progress remains visible while loading.
- A first inference request from New agent also loads the selected registered model automatically. Catalog discovery alone does not load models.
- Switching stops the previous service and waits for its GPU processes to disappear before loading the next model.
- Active inference requests, direct upstream connections, and managed dsh sessions using the model prevent switching and unloading. Other GPU jobs are never forcibly terminated.
- Idle models are unloaded after the configured interval and can be loaded by the next request.
- Closing the panel stops its polling. Missing GPU measurements are displayed as unavailable.

## Supported setup

The manager uses same-user systemd services on Linux, one NVIDIA GPU, and the existing local inference credential mechanism. Update Cockpit, both Telemetry endpoints, and the ORRERY Mail service handling peer relay. A Mac Cockpit can control a connected Linux peer.

The Dashboard must run in normal project mode. Fresh/global mode and unconfigured machines report why controls are unavailable. Each inference service binds to loopback and reports its registered model ID from `/v1/models`.

## Installation

The normal installer copies both `local_inference_broker.py` and `local_inference_manager.py` into `~/.agentstack/hooks/`. It does not register models, create or enable units, or stop running inference. Update live Mail using the [managed update procedure](https://github.com/gyroid-eth/orrery/blob/master/docs/en/agentstack-mail-update.md).

Create a known systemd user unit and a separate loopback port for each model. Save the following configuration at an absolute path, owned by the service user with mode `0600`. Unit names, ports, and memory requirements below are examples. Measure requirements with the actual inference engine rather than assuming that the model file size equals required VRAM.

```json
{
  "version": 1,
  "idle_seconds": 300,
  "session_process_names": ["dsh"],
  "models": [
    {"id": "model-a", "label": "Model A", "unit": "orrery-model-a.service", "upstream_port": 8003, "required_free_mib": 12000},
    {"id": "model-b", "label": "Model B", "unit": "orrery-model-b.service", "upstream_port": 8004, "required_free_mib": 16000}
  ]
}
```

Add `--lifecycle-config /absolute/path/models.json` to the existing broker unit. Its `--model` and `--upstream-port` must match the default registration. Its `--listen-port` must differ from every upstream port.

```ini
[Service]
ExecStart=
ExecStart=/usr/bin/python3 -I /absolute/install/hooks/local_inference_broker.py --profile local-models --model model-a --listen-port 8005 --upstream-port 8003 --lifecycle-config /absolute/path/models.json
RuntimeDirectory=orrery-local-inference
RuntimeDirectoryMode=0700
```

Keep `--seppia-compat 0.6.4` where the existing installation needs that version's cache-usage correction; reassess it when upgrading the engine. Preserve the mapping between the broker profile and native harness `credential_ref`. Model units should start on demand, with no competing automatic startup loading both models.

Run `systemctl --user daemon-reload`, restart the relevant broker unit, and verify registrations and state in Cockpit. Restarting the broker invalidates its short-lived inference tickets, so update it while inference sessions are idle.

## API and limits

`GET /api/local-inference` returns models, measured VRAM, and operation state. `POST /api/local-inference/action` accepts fixed `load`, `unload`, and `configure` operations. Remote controls use the existing authenticated peer relay. See the [API reference](api.en.md).

HTTP callers cannot supply service names, commands, or backend URLs. Dashboard communicates with the same-UID broker over a private Unix socket. Inference credentials and operator controls use separate paths.

Session detection recognizes managed dsh launches using `--profile orrery --patch .../native.patch.json`, and dsh arguments explicitly selecting a registered model. It cannot predict future requests from unknown harnesses. Unreadable recognized managed-session settings count as busy. Unregistered services and automatic multi-GPU allocation are unsupported.

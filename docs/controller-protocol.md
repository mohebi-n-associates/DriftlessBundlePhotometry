# Controller protocol contract

The planned timing controller is the authority for exposure identity, excitation
wavelength, commanded intensity, and all four behavior TTL inputs. The Python host
must never use GUI or operating-system timing to schedule exposure-critical signals.

Wire messages are newline-delimited `DBP1|JSON|CRC32` records. JSON is canonical,
UTF-8 encoded, versioned, sequenced, and protected by an eight-digit hexadecimal
CRC32. The streaming decoder accepts serial fragmentation, bounds its input buffer,
and rejects malformed, corrupt, unknown-version, and unknown-type messages.

Canonical means one spelling per message, and the decoder refuses any other: keys
sorted, no whitespace, no duplicate keys, UTF-8 characters unescaped, and no `NaN`
or `Infinity`. It matches Python's
`json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`.
The CRC32 is exactly eight upper-case hexadecimal digits. `version` must be the
integer `1` (not `true` or `1.0`).

Required lifecycle, as reported by the controller:

```text
DISCONNECTED --READY--> READY --ACK--> CONFIGURED --ARM--> ARMED --START--> RUNNING
                                       ^   ^------STOP------/                 |
                                       \------------------STOP---------------/
any state --ERROR--> ERROR --READY (after a reset and new handshake)--> READY
```

The host opens the port and sends `HELLO`. The controller answers `READY` with
`protocol_version` and `firmware` in its payload. The host sends `CONFIG` (channel
voltages, schedule, TTL edge selection, trigger timing, watchdog interval), and the
controller accepts it with an `ACK` whose payload names `config_sequence`, the
CONFIG's sequence number. Arming needs an accepted configuration. The controller
confirms `ARM`, `START`, and `STOP` by sending the same type. `TTL` edges may arrive
while armed (a TTL start condition) or running; `EXPOSURE` records only while running.
A `HELLO` from the controller after the handshake means it restarted and is an error.
`EXPOSURE` and `TTL` are immutable records with raw controller ticks. `HEARTBEAT`
flows both ways. `STOP`, disconnect, parse failure, watchdog expiry, reset, and
firmware error must disable every LED gate and drive intensity outputs to their
electrically characterized safe state.

What the host implements (tested against fake serial ports, not firmware):

- the codec and a bounded streaming decoder that never raises, reporting each damaged
  line in order with the messages around it;
- the lifecycle guard above (`ControllerLifecycleGuard`);
- `SerialControllerTransport`: `HELLO` on open, `handshake()` (waits for a valid
  `READY`), `configure()` (waits for the `ACK` naming its CONFIG), and `service()`
  (sends a `HEARTBEAT` every 0.5 s and raises a controller-disconnect fault when
  nothing has arrived for 2 s);
- a `STOP` before closing. If it cannot be sent, the port is still released and a
  controller-disconnect fault says the LEDs depend on the firmware's own watchdog.
  Serial-port errors are controller-disconnect faults, and one lock covers send, read,
  and close. Whether a controller that was never armed confirms `STOP` is not yet
  specified, so the host does not wait for a confirmation.

Not yet specified or enforced: per-stream sequence numbering for `EXPOSURE` and `TTL`,
and payload schemas for each message type. Both belong with the firmware design.
No firmware implements this protocol yet, and the Custom system records only from
the simulator. Firmware, integration with the matched camera stream, DAC selection,
electrical levels, trigger pulse widths, watchdog latency, and clock accuracy still
require hardware implementation and bench characterization before animal
experiments.

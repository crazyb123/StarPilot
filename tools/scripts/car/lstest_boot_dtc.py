#!/usr/bin/env python3
# One-shot boot-time DTC job (read -> clear -> read). Runs before pandad starts.
# Carrier params: LstestDtc is NOT registered in params_keys.h, so we also write
# the same text into PairingEmail (a registered STRING key) to get it into the log.
import time
import traceback

OUT = '/data/lstest_dtc.txt'
DONE = '/data/lstest_dtc_done2'
ADDRS = (0x750, 0x700, 0x7A1, 0x7B0, 0x7D2, 0x7C4, 0x780)   # 0x750 = fwdCamera (FCM)
FUNC = 0x7DF
GATE_SECS = 5.0
GATE_FRAMES = 200
CARRIERS = ('PairingEmail', 'LstestDtc')


def store(text):
    try:
        with open(OUT, 'w') as f:
            f.write(text)
    except Exception:
        pass
    for k in CARRIERS:
        try:
            from openpilot.common.params import Params
            Params().put(k, text[:4000], block=True)
        except Exception:
            pass


def bus_alive(p):
    n = 0
    t0 = time.time()
    while time.time() - t0 < GATE_SECS:
        n += len(p.can_recv())
        if n >= GATE_FRAMES:
            return True, n
        time.sleep(0.02)
    return n >= GATE_FRAMES, n


def read_all(p, tag, out):
    from opendbc.car.uds import UdsClient, SESSION_TYPE, DTC_REPORT_TYPE, DTC_STATUS_MASK_TYPE
    for addr in ADDRS:
        try:
            c = UdsClient(p, addr, bus=0)
            c.diagnostic_session_control(SESSION_TYPE.EXTENDED_DIAGNOSTIC)
            data = c.read_dtc_information(DTC_REPORT_TYPE.DTC_BY_STATUS_MASK,
                                          DTC_STATUS_MASK_TYPE.ALL)
            out.append('%s %03X: %r' % (tag, addr, data))
        except Exception as e:
            out.append('%s %03X: ERR %s' % (tag, addr, repr(e)[:120]))


def main():
    out = []
    try:
        from panda import Panda
        from opendbc.car.structs import CarParams
        from opendbc.car.uds import UdsClient, SESSION_TYPE, DTC_GROUP_TYPE

        p = Panda()
        p.set_safety_mode(CarParams.SafetyModel.elm327)

        alive, n = bus_alive(p)
        if not alive:
            store('SKIP: no CAN traffic (%d frames in %.0fs)' % (n, GATE_SECS))
            return

        out.append('panda ok  gate_frames=%d' % n)
        read_all(p, 'PRE ', out)

        try:
            c = UdsClient(p, FUNC, bus=0)
            try:
                c.diagnostic_session_control(SESSION_TYPE.EXTENDED_DIAGNOSTIC)
            except Exception as e:
                out.append('CLEAR ext-session ERR (functional, tolerated): %s' % repr(e)[:80])
            c.clear_diagnostic_information(DTC_GROUP_TYPE.ALL)
            out.append('CLEAR done')
        except Exception as e:
            out.append('CLEAR ERR %s' % repr(e)[:120])

        time.sleep(0.5)
        read_all(p, 'POST', out)
    except Exception:
        out.append('FATAL ' + traceback.format_exc().replace('\n', ' | ')[:1200])

    store('\n'.join(out))
    try:
        with open(DONE, 'w') as f:
            f.write('1')
    except Exception:
        pass


if __name__ == '__main__':
    main()

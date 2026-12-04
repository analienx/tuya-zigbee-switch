"""Executable design model for a future powered native lease aggregator.

Not sensor firmware and not proof of Zigbee delivery or lamp compatibility.
A powered implementation must supply authenticated session establishment,
monotonic time, bounded transport completion and target-authoritative fades.
"""
from dataclasses import dataclass
import unittest

@dataclass
class Lease:
    epoch: int
    seq: int | None = None
    expires: int = 0

class LeaseController:
    MAX_LEASE = 120
    def __init__(self, peers, light_on=False):
        self.peers = set(peers)
        self.leases = {}
        self.light_on = light_on
        self.owned = False
        self.manual_hold = False
        self.suppress = False
        self.last_now = 0

    def begin(self, peer, epoch, *, authenticated):
        # The powered adapter must validate a fresh challenge before this call.
        if not authenticated or peer not in self.peers:
            return False
        old = self.leases.get(peer)
        if old is not None and old.epoch == epoch:
            return True
        self.leases[peer] = Lease(epoch)
        return True

    def active(self, now):
        return any(l.expires > now for l in self.leases.values())

    def tick(self, now):
        if now < self.last_now:
            raise ValueError("monotonic time required")
        self.last_now = now
        if self.active(now):
            if not self.suppress and not self.light_on:
                self.light_on = self.owned = True
                return "on_previous"
        else:
            self.suppress = False
            if self.owned and not self.manual_hold and self.light_on:
                self.light_on = self.owned = False
                return "off_previous"
        return None

    def receive(self, peer, epoch, seq, admitted, seconds, now, *, authenticated):
        lease = self.leases.get(peer)
        if not authenticated or lease is None or lease.epoch != epoch:
            return None
        if not 0 <= seq <= 65535 or not 0 <= seconds <= self.MAX_LEASE:
            return None
        if admitted != bool(seconds):
            return None
        if lease.seq is not None and not 0 < (seq - lease.seq) % 65536 < 32768:
            return None
        if now < self.last_now:
            raise ValueError("monotonic time required")
        lease.seq = seq
        lease.expires = now + seconds if admitted else now
        return self.tick(now)

    def manual(self, on, now):
        self.tick(now)
        self.light_on = on
        self.owned = False
        self.manual_hold = on
        self.suppress = not on and self.active(now)

class SharedOccupancy(unittest.TestCase):
    def setUp(self):
        self.c = LeaseController({'a','b'})
        for peer in ('a','b'):
            self.assertTrue(self.c.begin(peer, 1, authenticated=True))

    def event(self, peer, seq, admitted, seconds, now, epoch=1, auth=True):
        return self.c.receive(peer,epoch,seq,admitted,seconds,now,authenticated=auth)

    def test_overlap_and_distinct_timeouts(self):
        self.assertEqual(self.event('a',1,True,35,0),'on_previous')
        self.assertIsNone(self.event('b',1,True,60,10))
        self.assertIsNone(self.event('a',2,False,0,35))
        self.assertTrue(self.c.light_on)
        self.assertIsNone(self.c.tick(69))
        self.assertEqual(self.c.tick(70),'off_previous')

    def test_lost_release_expires(self):
        self.event('a',1,True,35,0)
        self.assertEqual(self.c.tick(35),'off_previous')

    def test_duplicate_and_out_of_order_do_not_extend(self):
        self.event('a',65535,True,35,0)
        self.event('a',0,True,35,5)
        self.assertIsNone(self.event('a',65535,True,120,10))
        self.assertIsNone(self.event('a',0,True,120,15))
        self.assertEqual(self.c.tick(40),'off_previous')

    def test_untrusted_or_denied_motion_cannot_renew(self):
        self.assertIsNone(self.event('x',1,True,60,0))
        self.assertIsNone(self.event('a',1,True,60,0,auth=False))
        self.assertIsNone(self.event('a',1,False,60,0))
        self.assertFalse(self.c.light_on)

    def test_manual_off_suppresses_until_all_clear(self):
        self.event('a',1,True,35,0)
        self.c.manual(False,10)
        self.assertIsNone(self.event('b',1,True,60,20))
        self.assertFalse(self.c.light_on)
        self.c.tick(80)
        self.assertEqual(self.event('b',2,True,35,81),'on_previous')

    def test_manual_on_and_restart_do_not_force_off(self):
        self.c.manual(True,0)
        self.event('a',1,True,20,1)
        self.assertIsNone(self.c.tick(21))
        self.assertTrue(self.c.light_on)
        restarted = LeaseController({'a','b'},light_on=True)
        self.assertIsNone(restarted.tick(120))
        self.assertTrue(restarted.light_on)

    def test_old_session_and_overlong_lease_rejected(self):
        self.event('a',1,True,20,0)
        self.assertTrue(self.c.begin('a',2,authenticated=True))
        self.assertIsNone(self.event('a',2,True,120,1,epoch=1))
        self.assertIsNone(self.event('a',1,True,121,2,epoch=2))
        self.assertEqual(self.c.tick(3),'off_previous')

if __name__ == '__main__':
    unittest.main()

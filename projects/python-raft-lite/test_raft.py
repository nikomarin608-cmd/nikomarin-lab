import unittest

from raft import Cluster


class RaftTest(unittest.TestCase):
    def test_election_and_replication_commit(self):
        c = Cluster(3)
        self.assertTrue(c.elect(0))
        self.assertTrue(c.submit(0, "set x=1"))
        self.assertTrue(c.submit(0, "set y=2"))
        for n in c.nodes:
            self.assertEqual([e.command for e in n.log], ["set x=1", "set y=2"])
            self.assertEqual(n.commit_index, 1)

    def test_minority_partition_cannot_commit(self):
        c = Cluster(3)
        self.assertTrue(c.elect(0))
        c.partition(0, 1)
        c.partition(0, 2)  # leader isolated alone
        self.assertFalse(c.submit(0, "orphan"))
        # The other two elect a new leader and keep committing.
        self.assertTrue(c.elect(1))
        self.assertTrue(c.submit(1, "real"))
        c.heal()
        c.replicate(1)
        # Orphan entry is overwritten everywhere; committed one survives.
        for n in c.nodes:
            self.assertEqual([e.command for e in n.log], ["real"])

    def test_committed_entry_survives_leader_crash(self):
        c = Cluster(5)
        self.assertTrue(c.elect(0))
        self.assertTrue(c.submit(0, "durable"))
        c.nodes[0].alive = False
        self.assertTrue(c.elect(1))
        self.assertTrue(c.submit(1, "after"))
        for n in c.nodes[1:]:
            self.assertEqual([e.command for e in n.log], ["durable", "after"])
            self.assertEqual(n.commit_index, 1)

    def test_stale_candidate_cannot_win(self):
        c = Cluster(3)
        self.assertTrue(c.elect(0))
        c.partition(0, 2)
        c.partition(1, 2)  # node 2 misses the entry
        self.assertTrue(c.submit(0, "only-majority"))
        c.heal()
        # Node 2's log is behind: up-to-date nodes refuse their votes.
        # Its higher term still deposes leader 0 (correct Raft), so 0
        # must win a fresh election; the committed entry survives.
        self.assertFalse(c.elect(2))
        self.assertTrue(c.elect(0))
        self.assertTrue(c.submit(0, "next"))
        for n in c.nodes:
            self.assertEqual([e.command for e in n.log],
                             ["only-majority", "next"])

    def test_one_vote_per_term(self):
        c = Cluster(3)
        c.partition(0, 2)
        self.assertTrue(c.elect(0))  # votes: 0,1
        c.heal()
        # Node 1 already voted in this term; a same-term rival gets nothing.
        term = c.nodes[0].term
        _, granted = c.nodes[1].request_vote(term, 2, -1, 0)
        self.assertFalse(granted)

    def test_follower_catches_up_after_partition(self):
        c = Cluster(3)
        self.assertTrue(c.elect(0))
        c.partition(0, 2)
        c.partition(1, 2)
        for i in range(5):
            self.assertTrue(c.submit(0, f"cmd{i}"))
        c.heal()
        c.replicate(0)
        self.assertEqual(len(c.nodes[2].log), 5)
        self.assertEqual(c.nodes[2].commit_index, 4)


if __name__ == "__main__":
    unittest.main()

"""Deterministic Raft-lite simulation: leader election + log replication.

No sockets, no threads, no wall clock: a Cluster delivers messages only
when told to, so tests can script partitions and crashes exactly.
Safety properties exercised: at most one leader per term, committed
entries are never lost, followers' logs match the leader's prefix.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Entry:
    term: int
    command: str


@dataclass
class Node:
    id: int
    peers: list[int]
    state: str = "follower"  # follower | candidate | leader
    term: int = 0
    voted_for: int | None = None
    log: list[Entry] = field(default_factory=list)
    commit_index: int = -1
    votes: set[int] = field(default_factory=set)
    next_index: dict[int, int] = field(default_factory=dict)
    match_index: dict[int, int] = field(default_factory=dict)
    alive: bool = True

    # -- helpers ------------------------------------------------------
    def last_log_term(self) -> int:
        return self.log[-1].term if self.log else 0

    def majority(self) -> int:
        return (len(self.peers) + 1) // 2 + 1

    def _step_down(self, term: int) -> None:
        if term > self.term:
            self.term = term
            self.voted_for = None
        self.state = "follower"

    # -- RPC handlers (return reply or None) --------------------------
    def request_vote(self, term: int, candidate: int,
                     last_idx: int, last_term: int) -> tuple[int, bool]:
        if term < self.term:
            return self.term, False
        if term > self.term:
            self._step_down(term)
        log_ok = (last_term, last_idx) >= (self.last_log_term(), len(self.log) - 1)
        if log_ok and self.voted_for in (None, candidate):
            self.voted_for = candidate
            return self.term, True
        return self.term, False

    def append_entries(self, term: int, leader: int, prev_idx: int,
                       prev_term: int, entries: list[Entry],
                       leader_commit: int) -> tuple[int, bool]:
        if term < self.term:
            return self.term, False
        self._step_down(term)
        if prev_idx >= 0:
            if prev_idx >= len(self.log) or self.log[prev_idx].term != prev_term:
                return self.term, False
        # Overwrite conflicting suffix, keep matching prefix.
        for i, entry in enumerate(entries):
            idx = prev_idx + 1 + i
            if idx < len(self.log):
                if self.log[idx].term != entry.term:
                    self.log = self.log[:idx]
                    self.log.append(entry)
            else:
                self.log.append(entry)
        if leader_commit > self.commit_index:
            self.commit_index = min(leader_commit, len(self.log) - 1)
        return self.term, True


class Cluster:
    def __init__(self, size: int = 3):
        self.nodes = [Node(i, [j for j in range(size) if j != i])
                      for i in range(size)]
        self.blocked: set[frozenset[int]] = set()

    def partition(self, a: int, b: int) -> None:
        self.blocked.add(frozenset((a, b)))

    def heal(self) -> None:
        self.blocked.clear()

    def _can_talk(self, a: int, b: int) -> bool:
        return (self.nodes[a].alive and self.nodes[b].alive
                and frozenset((a, b)) not in self.blocked)

    def elect(self, candidate_id: int) -> bool:
        """Run one election round for candidate; True if it leads."""
        c = self.nodes[candidate_id]
        if not c.alive:
            return False
        c.term += 1
        c.state = "candidate"
        c.voted_for = c.id
        c.votes = {c.id}
        for peer in c.peers:
            if not self._can_talk(c.id, peer):
                continue
            term, granted = self.nodes[peer].request_vote(
                c.term, c.id, len(c.log) - 1, c.last_log_term())
            if term > c.term:
                c._step_down(term)
                return False
            if granted:
                c.votes.add(peer)
        if len(c.votes) >= c.majority():
            c.state = "leader"
            c.next_index = {p: len(c.log) for p in c.peers}
            c.match_index = {p: -1 for p in c.peers}
            self.replicate(c.id)  # heartbeat asserts authority
            return True
        c.state = "follower"
        return False

    def replicate(self, leader_id: int) -> None:
        leader = self.nodes[leader_id]
        if leader.state != "leader" or not leader.alive:
            return
        for peer in leader.peers:
            if not self._can_talk(leader_id, peer):
                continue
            follower = self.nodes[peer]
            # Back next_index down until the logs agree (log matching).
            while True:
                nxt = leader.next_index[peer]
                prev_idx = nxt - 1
                prev_term = leader.log[prev_idx].term if prev_idx >= 0 else 0
                term, ok = follower.append_entries(
                    leader.term, leader_id, prev_idx, prev_term,
                    leader.log[nxt:], leader.commit_index)
                if term > leader.term:
                    leader._step_down(term)
                    return
                if ok:
                    leader.match_index[peer] = len(leader.log) - 1
                    leader.next_index[peer] = len(leader.log)
                    break
                leader.next_index[peer] = max(0, nxt - 1)
        self._advance_commit(leader)

    def _advance_commit(self, leader: Node) -> None:
        # Commit the highest index stored on a majority, current term only.
        for idx in range(len(leader.log) - 1, leader.commit_index, -1):
            if leader.log[idx].term != leader.term:
                continue
            stored = 1 + sum(1 for p in leader.peers
                             if leader.match_index.get(p, -1) >= idx)
            if stored >= leader.majority():
                leader.commit_index = idx
                break

    def submit(self, leader_id: int, command: str) -> bool:
        leader = self.nodes[leader_id]
        if leader.state != "leader" or not leader.alive:
            return False
        leader.log.append(Entry(leader.term, command))
        self.replicate(leader_id)
        # Second pass so followers learn the new commit index.
        self.replicate(leader_id)
        return leader.commit_index == len(leader.log) - 1

    def leaders(self) -> list[Node]:
        return [n for n in self.nodes if n.state == "leader" and n.alive]

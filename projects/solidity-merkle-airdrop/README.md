# Merkle Airdrop (Solidity learning project)

> **Warning: learning project, unaudited. Never use it with real money.**
> It has not been deployed or tested on any network; the test below only
> compiles the contract and mirrors its Merkle math in JavaScript.

An ETH airdrop committed to a single Merkle root. The owner deploys with the
root, a deadline, and the ETH budget in one payable constructor. Each
allocation can be claimed once, with a Merkle proof, before the deadline.
After the deadline the owner sweeps whatever was not claimed.

## How it works

- **Leaf:** `keccak256(abi.encodePacked(index, account, amount))`. All three
  fields are fixed-size (32 + 20 + 32 = 84 bytes), so packed encoding is
  unambiguous, and a leaf preimage can never be mistaken for an internal
  node's 64-byte preimage.
- **Internal nodes:** sorted-pair hashing — `keccak256(min(a,b) ++ max(a,b))`,
  the same commutative scheme as OpenZeppelin's `MerkleProof`. Proof
  generation off-chain must use the same rule (see `compile-test.js`).
- **One claim per index:** a bitmap (`word = index >> 8`, `bit = index & 0xff`)
  records claims, far cheaper than a `mapping(address => bool)`. This means
  the allocator must assign **exactly one index per address**; the contract
  enforces once-per-index, not once-per-address.
- **Deadline boundary:** claims require `block.timestamp < deadline`; `sweep()`
  requires `block.timestamp >= deadline`. No gap, no overlap. The owner
  cannot sweep early, and nobody can claim late.
- **Immutable setup:** root, deadline, and owner are set at deployment and
  cannot change; there is no top-up function. A wrong root means redeploying.

## Security design

- **Proofs are bound to the caller:** the leaf is rebuilt from `msg.sender`,
  so a copied/front-run proof still pays only the account inside the leaf.
- **Checks-effects-interactions:** the claimed bit is set before the ETH
  transfer; if the transfer fails the whole transaction reverts, bit included.
- **Reentrancy guard** on both `claim` and `sweep` as defense in depth.
- **Custom errors** (`InvalidProof`, `AlreadyClaimed`, `ClaimClosed`,
  `SweepTooEarly`, …) instead of revert strings — cheaper and typed.
- Events for creation, each claim, and the sweep, for off-chain indexing.
- Known limits: if the budget is smaller than the allocations, late claimants
  revert on transfer; `block.timestamp` is miner-influenceable within seconds,
  so don't set a deadline where seconds matter.

## Run the test

Requires Node.js (with `keccak-256` in `crypto`, i.e. OpenSSL 3) and
[solc-js](https://www.npmjs.com/package/solc), kept outside the project:

```sh
npm install --prefix /tmp solc   # or anywhere outside this repo
SOLC_PATH=/tmp/node_modules/solc node compile-test.js
```

The test compiles `MerkleAirdrop.sol` (asserting no errors, exact ABI
functions/events/custom errors, and non-trivial bytecode), then builds a
4-leaf Merkle tree in JavaScript using real keccak-256 and the contract's
exact leaf packing and sorted-pair hashing, and checks that every proof
verifies while tampered amount/account/index, another leaf's proof, and a
truncated proof are all rejected. It mirrors the contract's math — it does
not execute EVM bytecode, so claim/sweep state transitions are untested here.

Expected output ends with:

```
SOLIDITY-OK checks=16 bytecode_bytes=3900 root=0x6f83aa585520b2ce67c3c4c424818366f6a5fbea68903e73361201d9a82d5fc4
```

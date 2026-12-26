// Compile with solc-js (installed in /tmp, not vendored) + verify the Merkle
// logic in JS exactly as the contract computes it (real keccak-256 via
// Node crypto, same leaf packing and sorted-pair hashing). This mirrors the
// contract's math; it does not execute EVM bytecode.
const fs = require("fs");
const crypto = require("crypto");
const assert = require("assert");
const solc = require(process.env.SOLC_PATH || "solc");

let checks = 0;
const ok = (cond, label) => { assert(cond, label); console.log("PASS", label); checks++; };

// --- compile + ABI shape ---
const src = fs.readFileSync(__dirname + "/MerkleAirdrop.sol", "utf8");
const input = { language: "Solidity", sources: { "MerkleAirdrop.sol": { content: src } },
  settings: { outputSelection: { "*": { "*": ["abi", "evm.bytecode"] } } } };
const out = JSON.parse(solc.compile(JSON.stringify(input)));
const errors = (out.errors || []).filter(e => e.severity === "error");
ok(errors.length === 0, "compiles with no errors" + (errors.length ? ": " + JSON.stringify(errors) : ""));
const c = out.contracts["MerkleAirdrop.sol"].MerkleAirdrop;
const names = type => c.abi.filter(x => x.type === type).map(x => x.name).sort();
ok(JSON.stringify(names("function")) ===
   JSON.stringify(["claim", "deadline", "isClaimed", "leafFor", "merkleRoot", "owner", "sweep"]),
   "ABI functions exact");
ok(JSON.stringify(names("event")) === JSON.stringify(["AirdropCreated", "Claimed", "Swept"]), "ABI events exact");
ok(names("error").includes("InvalidProof") && names("error").includes("AlreadyClaimed") &&
   names("error").includes("SweepTooEarly") && names("error").length === 12, "ABI custom errors present");
const claim = c.abi.find(x => x.name === "claim");
ok(claim.inputs.map(i => i.type).join(",") === "uint256,uint256,bytes32[]", "claim(index,amount,proof) signature");
ok(c.evm.bytecode.object.length > 100, "bytecode non-trivial (" + c.evm.bytecode.object.length / 2 + " bytes)");

// --- Merkle tree mirror (keccak256, packed leaf, sorted pairs) ---
const keccak = buf => crypto.createHash("keccak-256").update(buf).digest();
ok(keccak(Buffer.alloc(0)).toString("hex") ===
   "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470", "keccak-256 known vector");
const u256 = n => Buffer.from(BigInt(n).toString(16).padStart(64, "0"), "hex");
const leaf = (index, account, amount) => // abi.encodePacked(uint256,address,uint256) = 84 bytes
  keccak(Buffer.concat([u256(index), Buffer.from(account.slice(2), "hex"), u256(amount)]));
const hashPair = (a, b) => keccak(Buffer.concat(Buffer.compare(a, b) < 0 ? [a, b] : [b, a]));
ok(hashPair(u256(1), u256(2)).equals(hashPair(u256(2), u256(1))), "sorted-pair hashing is commutative");

const allocs = [ // index, account, amount (wei) — throwaway test addresses
  [0, "0x1111111111111111111111111111111111111111", 100n],
  [1, "0x2222222222222222222222222222222222222222", 200n],
  [2, "0x3333333333333333333333333333333333333333", 300n],
  [3, "0x4444444444444444444444444444444444444444", 400n],
];
const leaves = allocs.map(a => leaf(...a));
const level1 = [hashPair(leaves[0], leaves[1]), hashPair(leaves[2], leaves[3])];
const root = hashPair(level1[0], level1[1]);
const proofFor = i => [leaves[i ^ 1], level1[i >> 1 ^ 1]]; // sibling leaf, then sibling subtree
const verify = (leafHash, proof, rootHash) =>
  proof.reduce((acc, sib) => hashPair(acc, sib), leafHash).equals(rootHash);

ok(allocs.every((a, i) => proofFor(i).length === 2 && verify(leaves[i], proofFor(i), root)),
   "4-leaf tree: every proof verifies against root");
ok(!verify(leaf(0, allocs[0][1], 101n), proofFor(0), root), "tampered amount rejected");
ok(!verify(leaf(0, allocs[1][1], 100n), proofFor(0), root), "tampered account rejected");
ok(!verify(leaf(9, allocs[0][1], 100n), proofFor(0), root), "wrong index rejected");
ok(!verify(leaves[0], proofFor(1), root), "another leaf's proof rejected");
ok(verify(leaves[0], [], leaves[0]), "single-leaf tree: root is the leaf, empty proof");
ok(!verify(leaves[0], [leaves[1]], root), "truncated proof rejected");

// Bitmap word/bit math mirrors isClaimed: index 255 and 256 sit in different words.
const wordBit = i => [i >> 8, 1n << BigInt(i & 0xff)];
ok(wordBit(255)[0] === 0 && wordBit(256)[0] === 1 && wordBit(257)[1] === 2n, "bitmap word/bit boundaries");

console.log(`SOLIDITY-OK checks=${checks} bytecode_bytes=${c.evm.bytecode.object.length / 2} root=0x${root.toString("hex")}`);

// Compile with solc-js (installed in /tmp, not vendored) and assert no errors + ABI shape.
const fs = require("fs");
const solc = require(process.env.SOLC_PATH || "solc");
const src = fs.readFileSync(__dirname + "/Escrow.sol", "utf8");
const input = { language: "Solidity", sources: { "Escrow.sol": { content: src } },
  settings: { outputSelection: { "*": { "*": ["abi", "evm.bytecode"] } } } };
const out = JSON.parse(solc.compile(JSON.stringify(input)));
const errors = (out.errors || []).filter(e => e.severity === "error");
if (errors.length) { console.error(errors); process.exit(1); }
const c = out.contracts["Escrow.sol"].Escrow;
const fns = c.abi.filter(x => x.type === "function").map(x => x.name).sort();
console.assert(JSON.stringify(fns) === JSON.stringify(["amount","buyer","done","fund","funded","refund","release","seller"]), fns);
console.assert(c.evm.bytecode.object.length > 100);
console.log("SOLIDITY-OK bytecode_bytes=" + c.evm.bytecode.object.length / 2);

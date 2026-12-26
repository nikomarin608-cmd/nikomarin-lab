// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// Merkle airdrop: owner funds ETH + commits a Merkle root at deploy time.
/// Each allocation (index, account, amount) can be claimed once, with a proof,
/// before the deadline. After the deadline the owner sweeps what is left.
/// Leaf: keccak256(abi.encodePacked(index, account, amount)) — all fields are
/// fixed-size (32+20+32 bytes), so packed encoding is unambiguous here.
/// Internal nodes hash the sorted pair (commutative), OpenZeppelin-style.
/// Learning project, unaudited — never use with real money.
contract MerkleAirdrop {
    address public immutable owner;
    bytes32 public immutable merkleRoot;
    uint256 public immutable deadline; // claims: timestamp < deadline; sweep: >= deadline

    mapping(uint256 => uint256) private claimedBitmap; // word = index >> 8, bit = index & 0xff
    bool private locked;

    event AirdropCreated(bytes32 merkleRoot, uint256 deadline, uint256 budget);
    event Claimed(uint256 indexed index, address indexed account, uint256 amount);
    event Swept(address indexed owner, uint256 amount);

    error NotOwner();
    error ZeroRoot();
    error BadDeadline();
    error ZeroBudget();
    error ClaimClosed();
    error AlreadyClaimed();
    error InvalidProof();
    error ZeroAmount();
    error SweepTooEarly();
    error NothingToSweep();
    error TransferFailed();
    error Reentrant();

    modifier onlyOwner() {
        if (msg.sender != owner) revert NotOwner();
        _;
    }
    modifier nonReentrant() {
        if (locked) revert Reentrant();
        locked = true;
        _;
        locked = false;
    }

    constructor(bytes32 _merkleRoot, uint256 _deadline) payable {
        if (_merkleRoot == bytes32(0)) revert ZeroRoot();
        if (_deadline <= block.timestamp) revert BadDeadline();
        if (msg.value == 0) revert ZeroBudget();
        owner = msg.sender;
        merkleRoot = _merkleRoot;
        deadline = _deadline;
        emit AirdropCreated(_merkleRoot, _deadline, msg.value);
    }

    function isClaimed(uint256 index) public view returns (bool) {
        return claimedBitmap[index >> 8] & (1 << (index & 0xff)) != 0;
    }

    function leafFor(uint256 index, address account, uint256 amount) public pure returns (bytes32) {
        return keccak256(abi.encodePacked(index, account, amount));
    }

    /// Claim the allocation bound to msg.sender: a copied proof still pays
    /// only the account inside the leaf, so front-running cannot steal it.
    function claim(uint256 index, uint256 amount, bytes32[] calldata proof) external nonReentrant {
        if (block.timestamp >= deadline) revert ClaimClosed();
        if (amount == 0) revert ZeroAmount();
        if (isClaimed(index)) revert AlreadyClaimed();
        if (!_verify(proof, leafFor(index, msg.sender, amount))) revert InvalidProof();

        // Effects before interaction (CEI); a failed transfer reverts the bit too.
        claimedBitmap[index >> 8] |= (1 << (index & 0xff));
        (bool ok, ) = msg.sender.call{value: amount}("");
        if (!ok) revert TransferFailed();
        emit Claimed(index, msg.sender, amount);
    }

    /// Owner reclaims the unclaimed remainder — only after the deadline.
    function sweep() external onlyOwner nonReentrant {
        if (block.timestamp < deadline) revert SweepTooEarly();
        uint256 amount = address(this).balance;
        if (amount == 0) revert NothingToSweep();
        (bool ok, ) = owner.call{value: amount}("");
        if (!ok) revert TransferFailed();
        emit Swept(owner, amount);
    }

    function _verify(bytes32[] calldata proof, bytes32 leaf) private view returns (bool) {
        bytes32 computed = leaf;
        for (uint256 i = 0; i < proof.length; i++) {
            bytes32 sibling = proof[i];
            computed = computed < sibling
                ? keccak256(abi.encodePacked(computed, sibling))
                : keccak256(abi.encodePacked(sibling, computed));
        }
        return computed == merkleRoot;
    }
}

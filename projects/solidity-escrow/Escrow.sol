// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// Simple escrow: buyer deposits, seller paid on release, buyer refunded on cancel.
/// Checks-effects-interactions + reentrancy guard. Testnet/learning only.
contract Escrow {
    address public immutable buyer;
    address public immutable seller;
    uint256 public amount;
    bool public funded;
    bool public done;
    bool private locked;

    event Funded(uint256 amount);
    event Released(uint256 amount);
    event Refunded(uint256 amount);

    modifier onlyBuyer() { require(msg.sender == buyer, "not buyer"); _; }
    modifier nonReentrant() { require(!locked, "reentrant"); locked = true; _; locked = false; }

    constructor(address _seller) {
        require(_seller != address(0) && _seller != msg.sender, "bad seller");
        buyer = msg.sender;
        seller = _seller;
    }
    function fund() external payable onlyBuyer {
        require(!funded && !done && msg.value > 0, "bad fund");
        funded = true; amount = msg.value;
        emit Funded(amount);
    }
    function release() external onlyBuyer nonReentrant {
        require(funded && !done, "not funded");
        done = true; uint256 a = amount; amount = 0;
        (bool ok, ) = seller.call{value: a}("");
        require(ok, "pay failed");
        emit Released(a);
    }
    function refund() external onlyBuyer nonReentrant {
        require(funded && !done, "not funded");
        done = true; uint256 a = amount; amount = 0;
        (bool ok, ) = buyer.call{value: a}("");
        require(ok, "refund failed");
        emit Refunded(a);
    }
}

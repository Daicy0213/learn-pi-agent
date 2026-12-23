"""练习用的运费计算器。这里故意保留了一个边界错误。"""


def shipping_fee(subtotal: int) -> int:
    """按整数元计算非负订单金额 subtotal 的运费，满 100 元免运费，否则收 8 元。"""
    return 0 if subtotal > 100 else 8

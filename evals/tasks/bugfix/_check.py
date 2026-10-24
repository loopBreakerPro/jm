from calc import add, mul

assert add(2, 3) == 5, f"add(2,3) = {add(2, 3)}"
assert add(-1, 1) == 0, f"add(-1,1) = {add(-1, 1)}"
assert add(0, 0) == 0
assert mul(3, 4) == 12
print("CHECK_OK")

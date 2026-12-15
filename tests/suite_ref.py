"""What tests/tc_tools/suite.c must print, worked out again in Python (the same generator, the same steps)."""
import math


def _fibr(n):
    return n if n < 2 else _fibr(n - 1) + _fibr(n - 2)


def _collatz(n):
    k = 0
    while n != 1:
        n = 3 * n + 1 if n % 2 else n // 2
        k += 1
    return k


def _vm(code):
    pc, st, steps = 0, [], 0
    while steps < 1000:
        op = code[pc]
        pc += 1
        steps += 1
        if op == 1:
            st.append(code[pc])
            pc += 1
        elif op in (2, 3, 4):
            b = st.pop()
            st[-1] = st[-1] + b if op == 2 else st[-1] * b if op == 3 else st[-1] - b
        elif op == 5:
            st.append(st[-1])
        elif op == 6:
            t = st.pop()
            pc = code[pc] if t else pc + 1
        elif op == 7:
            break
    return st[-1], len(st), steps


def _suite():
    seed = 7
    arr = []
    for _ in range(40):
        seed = (seed * 37 + 11) % 1009
        arr.append(seed % 1000)
    out = [f"gcd {sum(math.gcd(i, 36) for i in range(1, 61))} 27720"]
    primes = [n for n in range(2, 500) if all(n % d for d in range(2, math.isqrt(n) + 1))]
    out.append(f"primes {len(primes)} {primes[-1]}")
    out.append(f"sqrt {math.isqrt(1000000)} {math.isqrt(99999)} {pow(7, 100, 1009)}")
    out.append("perfect " + " ".join(str(n) for n in range(2, 50) if sum(d for d in range(1, n) if n % d == 0) == n))
    x, y = 0, 1
    for _ in range(20):
        x, y = y, x + y
    out.append(f"fib {x} {_fibr(15)}")
    best, at = max((_collatz(i), -i) for i in range(1, 60))
    out.append(f"collatz {-at} {best}")
    srt = sorted(arr)
    out.append(f"sorted 1 1 {sum((i + 1) * v for i, v in enumerate(srt)) % 100003} {srt[0]} {srt[-1]}")
    out.append("tiny c compiler"[::-1])
    names = ["level", "tiny", "noon", "compiler", "radar", "weights"]
    words = ["the", "quick", "brown", "fox", "jumps", "over", "the", "lazy", "dog"]
    out.append(f"pal {sum(n == n[::-1] for n in names)} {sum(c in 'aeiou' for n in names for c in n)} {len(words)}")
    out += ["".join(chr((ord(c) - 97 + 3) % 26 + 97) if c.islower() else c for c in "hello tiny world"), "hello tiny world", "a3b1c2d5"]
    m1 = [[i % 5 + 1 for i in range(r * 4, r * 4 + 4)] for r in range(4)]
    m2 = [[(i * 3) % 7 for i in range(r * 4, r * 4 + 4)] for r in range(4)]

    def mul(p, q):
        return [[sum(p[i][k] * q[k][j] for k in range(4)) for j in range(4)] for i in range(4)]
    m4 = mul(mul(m1, m2), mul(m1, m2))
    out.append(f"mat {sum(m4[i][i] for i in range(4))} {sum(map(sum, m4))}")
    r2, r1 = _vm([1, 2, 1, 3, 2, 1, 4, 3, 5, 3, 1, 7, 4, 7]), _vm([1, 5, 5, 1, -1, 2, 5, 6, 2, 7])
    dead, pos, left, last = [0] * 41, 40, 41, 0
    while left:
        cnt = 0
        while cnt < 3:
            pos = (pos + 1) % 41
            cnt += not dead[pos]
        dead[pos], left, last = 1, left - 1, pos + 1
    out.append(f"vm {r2[0]} {r2[2]} {r1[0]} {r1[1]} {r1[2]} {last}")
    out.append(f"base {bin(2024)[2:]} {oct(2024)[2:]} {hex(2024)[2:]} {sum(i.bit_count() for i in range(256))}")
    return "\n".join(out) + "\n"


SUITE_OUT = _suite()

// Parity harness for engine/fast_head.h vs upstream hull2d_cht.h HardAttentionHead (built by tests/test_fast_engine.py).
// Random insert/query streams over several key families (kernel-like position heads, parabola memory heads, few-slope
// heads, random doubles) and every query sign; armed turns are rolled back and compared against a deep copy of the
// upstream head. Outputs must match bit-for-bit (memcmp). Exit 0 = parity.
#include <cstdio>
#include <cstring>
#include <random>
#include "fast_head.h"

static int fails = 0;
static void cmp(const HardAttentionHead& a, const FastHead& b, const double q[2], TieBreak tb, long step, int fam) {
    double oa[2] = {7, 7}, ob[2] = {7, 7};
    bool ra = a.query(q, tb, oa), rb = b.query(q, tb, ob);
    if (ra != rb || memcmp(oa, ob, sizeof oa)) {
        if (fails++ < 10) fprintf(stderr, "MISMATCH fam %d step %ld q=(%.17g,%.17g) up=(%.17g,%.17g) fast=(%.17g,%.17g)\n", fam, step, q[0], q[1], oa[0], oa[1], ob[0], ob[1]);
    }
}

int main(int argc, char** argv) {
    unsigned seed = argc > 1 ? (unsigned)atoi(argv[1]) : 1;
    std::mt19937_64 rng(seed);
    auto U = [&](double lo, double hi) { return std::uniform_real_distribution<double>(lo, hi)(rng); };
    auto I = [&](long lo, long hi) { return std::uniform_int_distribution<long>(lo, hi)(rng); };
    long conv = 0;
    for (int fam = 0; fam < 5; fam++) for (int tb_i = 0; tb_i < 2; tb_i++) {
        TieBreak tb = tb_i ? TieBreak::LATEST : TieBreak::AVERAGE;
        HardAttentionHead a, snap_a; FastHead b; bool armed = false;
        int N = 6000;
        for (long t = 0; t < N; t++) {
            double k[2], v[2] = {(double)I(-3, 300), (double)I(0, 1)}, q[2];
            long addr = I(0, fam == 4 ? 4000 : 60);
            switch (fam) {
                case 0: k[0] = 2.0 * t; k[1] = (double)I(0, 1); break;                                    // latest/flag heads
                case 1: k[0] = 2.0 * t; k[1] = -(double)t * t + 1.0 / (t + 2); break;                     // position heads
                case 2: k[0] = 2.0 * addr; k[1] = I(0, 3) ? -(double)addr * addr + t * 1e-6 : -1e30; break; // memory heads
                case 3: k[0] = (double)I(0, 3); k[1] = (double)I(0, 2); break;                             // few slopes, ties
                default: k[0] = 2.0 * addr; k[1] = -(double)addr * addr + t * 1e-6; break;                // many addresses -> multiset
            }
            a.insert(k, v, (int)t); b.insert(k, v, (int)t);
            for (int r = 0; r < 3; r++) {
                int qs = (int)I(0, 9);
                double s = 14142135623.730951;
                if (qs < 6) { q[0] = s * (fam <= 1 ? (double)I(0, t + 2) : (double)I(-2, 8000)); q[1] = s; }
                else if (qs < 8) { q[0] = U(-5, 5); q[1] = U(-3, 3); }
                else if (qs == 8) { q[0] = U(-5, 5); q[1] = 0.0; }
                else { q[0] = 0.0; q[1] = 0.0; }
                cmp(a, b, q, tb, t, fam);
            }
            if (t % 500 == 100) { snap_a = a; b.arm(); armed = true; }
            if (armed && t % 500 == 300) {
                if (I(0, 1)) { a = snap_a; b.restore(); }   // roll the turn back
                b.disarm(); armed = false;
            }
        }
        conv += b.upper.conversions + b.lower.conversions;
    }
    printf("{\"fails\": %d, \"conversions\": %ld}\n", fails, conv);
    return fails ? 1 : 0;
}

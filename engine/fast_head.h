#pragma once
/*
 * fast_head.h - bit-exact replacement for hull2d_cht.h's HardAttentionHead (Issue #8).
 *
 * Same algorithm, same arithmetic, same tie-breaking as upstream's dynamic CHT (_HullCHT::add_line and
 * HullHalf::query are transcribed step by step), but each envelope lives in a sorted contiguous vector instead of a
 * std::multiset:
 *   - the large heads of the kernel (position / "latest" heads, kx = 2*pos) only ever insert at the back, so an
 *     insert is O(1) amortized with no allocation and a query is a binary search over contiguous breakpoints;
 *   - small envelopes (the lower halves, memory heads with a few hundred live addresses) take a short memmove;
 *   - a half that would need a large memmove (insert more than FH_MAX_SHIFT lines from the back) is converted
 *     once, exactly (same lines, same breakpoints p), to upstream's multiset _HullCHT and stays there.
 *
 * Copy-on-write turn snapshots: arm() starts an undo log. Only mutations of lines that existed at arm time are logged
 * (watermark 'base'; lines appended after arm are simply truncated), so arm/commit are O(heads) and restore is
 * O(mutations in the turn) instead of deep-copying every envelope (O(context)) on every armed command.
 */
#include <algorithm>
#include <limits>
#include <vector>

#include "hull2d_cht.h"

#ifndef FH_FULL_COPY
#define FH_FULL_COPY 256
#endif
#ifndef FH_MAX_SHIFT
#define FH_MAX_SHIFT 64
#endif

struct FastHalf {
    struct L { double m = 0, b = 0; long double p = 0; HullMeta meta; };
    struct Rec { int op; int idx; L line; };   // op 0 = INSERT(idx), 1 = ERASE(idx, line), 2 = SET(idx, old line)
    static constexpr long double INF = std::numeric_limits<long double>::infinity();

    bool is_upper = true;
    bool vec = true;              // false -> multiset fallback (ms)
    std::vector<L> v;
    _HullCHT ms;
    long conversions = 0;
    // undo log
    bool armed = false, full = false; size_t base = 0; std::vector<Rec> log;   // full: small envelope copied at arm, no log
    bool snap_vec_mode = true; std::vector<L> snap_v; _HullCHT snap_ms; bool snap_v_valid = false;

    explicit FastHalf(bool upper = true) : is_upper(upper) {}
    int size() const { return vec ? (int)v.size() : ms.size(); }
    bool empty() const { return vec ? v.empty() : ms.empty(); }

    // ---- logged primitive mutations (vector mode)
    void setp(size_t i, long double p) {
        if (armed && !full && i < base) log.push_back({2, (int)i, v[i]});
        v[i].p = p;
    }
    void setline(size_t i, const L& l) {
        if (armed && !full && i < base) log.push_back({2, (int)i, v[i]});
        v[i] = l;
    }
    void erase(size_t i) {
        if (armed && !full && i < base) { log.push_back({1, (int)i, v[i]}); base--; }
        v.erase(v.begin() + i);
    }
    void insert_at(size_t i, const L& l) {
        if (armed && !full && i < base) { log.push_back({0, (int)i, L{}}); base++; }
        v.insert(v.begin() + i, l);
    }

    // _HullCHT::isect, y == v.size() means end()
    bool isect(size_t x, size_t y) {
        if (y == v.size()) { setp(x, INF); return false; }
        long double np;
        if (v[x].m == v[y].m) np = (v[x].b >= v[y].b ? INF : -INF);
        else np = ((long double)v[y].b - (long double)v[x].b) / ((long double)v[x].m - (long double)v[y].m);
        setp(x, np);
        return np >= v[y].p;
    }
    size_t lb_slope(double m) const {
        if (v.empty() || v.back().m < m) return v.size();            // monotone fast paths (same answer)
        if (v.front().m >= m) return 0;
        return (size_t)(std::lower_bound(v.begin(), v.end(), m, [](const L& a, double mm) { return a.m < mm; }) - v.begin());
    }

    void to_multiset() {
        if (armed && !snap_v_valid) {   // keep the arm-time vector state for restore
            snap_v = v; undo_into(snap_v); snap_v_valid = true;
        }
        ms.clear();
        for (auto& l : v) { _HullCHT::Line nl; nl.m = l.m; nl.b = l.b; nl.p = l.p; nl.meta = l.meta; ms.lines.insert(ms.lines.end(), nl); }
        v.clear(); v.shrink_to_fit(); vec = false; conversions++;
    }

    // transcription of _HullCHT::add_line on the vector
    void add_line(double m, double b, const HullMeta& meta) {
        if (!vec) { ms.add_line(m, b, meta); return; }
        size_t it = lb_slope(m);
        if (v.size() - it > FH_MAX_SHIFT) { to_multiset(); ms.add_line(m, b, meta); return; }
        L nl; nl.m = m; nl.b = b; nl.meta = meta;
        if (it != v.size() && v[it].m == m) {
            if (v[it].b == b) { L merged = v[it]; merged.meta.merge(meta); erase(it); nl = merged; }
            else if (v[it].b >= b) return;
            else erase(it);
        } else if (it != 0) {
            size_t i2 = it - 1;
            if (v[i2].m == m) {
                if (v[i2].b == b) { L merged = v[i2]; merged.meta.merge(meta); erase(i2); nl = merged; }
                else if (v[i2].b >= b) return;
                else erase(i2);
            }
        }
        size_t pos = lb_slope(m);   // multiset insert position (slopes are unique in the envelope)
        insert_at(pos, nl);
        size_t y = pos, x = pos;
        while (isect(y, y + 1)) erase(y + 1);
        if (x != 0) { x--; if (isect(x, y)) { erase(y); isect(x, y); } }
        while (x != 0) { y = x; x--; if (v[x].p >= v[y].p) { erase(y); isect(x, y); } else break; }
    }

    void insert(double kx, double ky, const double val[2], int seq) {
        HullMeta meta; meta.add(val, seq);
        if (is_upper) add_line(kx, ky, meta); else add_line(-kx, -ky, meta);
    }

    // DMA: replace what the lines of slope m return (their keys, hence the envelope, stay). Slopes are even integers; without
    // --snap they carry rounding errors, so one address can own several lines. Logged like setline while armed (a poke in a host
    // call is undone with its turn); the multiset keeps no log, but its arm-time copy (or the vector copy made when it was converted) restores it.
    bool set_meta(double m, const HullMeta& meta) {
        bool found = false;
        auto set = [&](double b, HullMeta& old) { if (b >= -1e29) { old = meta; found = true; } };
        if (vec) {
            for (size_t i = lb_slope(m - 0.5); i < v.size() && v[i].m < m + 0.5; i++) {
                if (v[i].b >= -1e29 && armed && !full && i < base) log.push_back({2, (int)i, v[i]});
                set(v[i].b, v[i].meta);
            }
            return found;
        }
        _HullCHT::Line k; k.m = m - 0.5;
        for (auto it = ms.lines.lower_bound(k); it != ms.lines.end() && it->m < m + 0.5; ++it) set(it->b, const_cast<HullMeta&>(it->meta));
        return found;
    }

    size_t argmax(long double x) const {
        // first i with !(p < x) (== std::partition_point on the sorted breakpoints); gallop from the back, where the
        // position / latest heads look
        size_t n = v.size(), hi = n, step = 1;
        while (hi > 0 && !(v[hi - 1].p < x)) { size_t nh = hi > step ? hi - step : 0; if (!(v[nh].p < x)) { hi = nh; step <<= 1; } else break; }
        size_t lo = 0;
        if (hi > 0) lo = (size_t)(std::partition_point(v.begin(), v.begin() + hi, [x](const L& l) { return l.p < x; }) - v.begin());
        size_t i = hi > 0 ? lo : 0;
        if (i == v.size()) i = v.size() - 1;
        return i;
    }

    // transcription of HullHalf::query
    bool query(double qx, double qy, TieBreak tb, double out[2]) const {
        if (!vec) return query_ms(qx, qy, tb, out);
        if (v.empty()) return false;
        if (qy == 0.0) {
            long double x = (qx >= 0 ? INF : -INF);
            v[argmax(x)].meta.resolve(tb, out);
            return true;
        }
        long double mm = (long double)qx / (long double)qy;
        size_t bi = argmax(mm);
        double kx_best = is_upper ? v[bi].m : -v[bi].m;
        double ky_best = is_upper ? v[bi].b : -v[bi].b;
        double best_score = qx * kx_best + qy * ky_best;
        HullMeta combined; combined.merge(v[bi].meta);
        for (size_t l = bi; l > 0; l--) {
            const L& pr = v[l - 1];
            double s = qx * (is_upper ? pr.m : -pr.m) + qy * (is_upper ? pr.b : -pr.b);
            if (s == best_score) combined.merge(pr.meta); else break;
        }
        for (size_t r = bi + 1; r < v.size(); r++) {
            double s = qx * (is_upper ? v[r].m : -v[r].m) + qy * (is_upper ? v[r].b : -v[r].b);
            if (s == best_score) combined.merge(v[r].meta); else break;
        }
        combined.resolve(tb, out);
        return true;
    }
    bool query_ms(double qx, double qy, TieBreak tb, double out[2]) const {   // HullHalf::query on the multiset
        if (ms.empty()) return false;
        auto K = [&](const _HullCHT::Line& l) { return qx * (is_upper ? l.m : -l.m) + qy * (is_upper ? l.b : -l.b); };
        if (qy == 0.0) { ms.argmax(qx >= 0 ? INF : -INF)->meta.resolve(tb, out); return true; }
        long double mm = (long double)qx / (long double)qy;
        auto best_it = ms.argmax(mm);
        double best_score = K(*best_it);
        HullMeta combined; combined.merge(best_it->meta);
        auto itL = best_it;
        while (itL != ms.lines.begin()) { auto pr = std::prev(itL); if (K(*pr) == best_score) { combined.merge(pr->meta); itL = pr; } else break; }
        auto itR = std::next(best_it);
        while (itR != ms.lines.end()) { if (K(*itR) == best_score) { combined.merge(itR->meta); ++itR; } else break; }
        combined.resolve(tb, out);
        return true;
    }

    // ---- snapshots
    void undo_into(std::vector<L>& w) const {
        w.resize(base);
        for (size_t k = log.size(); k-- > 0;) {
            const Rec& r = log[k];
            if (r.op == 0) w.erase(w.begin() + r.idx);
            else if (r.op == 1) w.insert(w.begin() + r.idx, r.line);
            else w[r.idx] = r.line;
        }
    }
    void arm() {
        log.clear(); armed = true; snap_v_valid = false; snap_v.clear(); full = false;
        snap_vec_mode = vec;
        if (vec && v.size() <= FH_FULL_COPY) { snap_v = v; snap_v_valid = true; full = true; snap_ms.clear(); }  // O(1): tiny envelope
        else if (vec) { base = v.size(); snap_ms.clear(); }
        else snap_ms = ms;
    }
    void disarm() { armed = false; full = false; log.clear(); log.shrink_to_fit(); snap_v.clear(); snap_v_valid = false; snap_ms.clear(); }
    void restore() {
        if (!armed) return;
        if (snap_vec_mode && full) { v = snap_v; ms.clear(); vec = true; return; }
        if (snap_vec_mode) {
            if (vec) undo_into(v);
            else { v = snap_v; ms.clear(); vec = true; }
            base = v.size(); log.clear(); snap_v.clear(); snap_v_valid = false;
        } else {
            ms = snap_ms; vec = false; v.clear();
        }
    }
};

struct FastHead {
    FastHalf upper{true};
    FastHalf lower{false};
    HullMeta global, left_meta, right_meta;
    double min_kx = std::numeric_limits<double>::infinity();
    double max_kx = -std::numeric_limits<double>::infinity();
    int n = 0;
    struct Scal { HullMeta global, left_meta, right_meta; double min_kx, max_kx; int n; } snap{};

    void insert(const double key[2], const double val[2], int seq = 0) {
        global.add(val, seq);
        if (key[0] < min_kx) { min_kx = key[0]; left_meta = {}; }
        if (key[0] == min_kx) left_meta.add(val, seq);
        if (key[0] > max_kx) { max_kx = key[0]; right_meta = {}; }
        if (key[0] == max_kx) right_meta.add(val, seq);
        upper.insert(key[0], key[1], val, seq);
        lower.insert(key[0], key[1], val, seq);
        n++;
    }
    bool query(const double q[2], TieBreak tb, double out[2]) const {
        double qx = q[0], qy = q[1];
        if (qy == 0.0) {
            if (qx > 0.0) right_meta.resolve(tb, out);
            else if (qx < 0.0) left_meta.resolve(tb, out);
            else global.resolve(tb, out);
            return true;
        }
        if (qy > 0.0) return upper.query(qx, qy, tb, out);
        return lower.query(qx, qy, tb, out);
    }
    void arm() { snap = {global, left_meta, right_meta, min_kx, max_kx, n}; upper.arm(); lower.arm(); }
    void disarm() { upper.disarm(); lower.disarm(); }
    void restore() {
        global = snap.global; left_meta = snap.left_meta; right_meta = snap.right_meta;
        min_kx = snap.min_kx; max_kx = snap.max_kx; n = snap.n;
        upper.restore(); lower.restore();
    }
};

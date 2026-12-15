/* Fast C99 obstacle rasterizer + 2-pass Chamfer octile heuristic + 2-layer A*
 * for kicadgen/pcb.py. Compiled on-demand to _astar_fast.so via gcc -O3.
 */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    int32_t kind;        /* 0=rect(cx,cy,hx,hy), 1=circle(cx,cy,rr), 2=seg(ax,ay,bx,by,hw) */
    int32_t layer_mask;  /* bit 0 = F.Cu, bit 1 = B.Cu */
    float p0, p1, p2, p3, p4;
} Shape;

static inline int clampi(int v, int lo, int hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

void rasterize_shapes(
    int nx, int ny, float grid, float r,
    const Shape *shapes, int nshapes,
    uint8_t *bl0, uint8_t *bl1
) {
    const float r2 = r * r;
    const float inv_g = 1.0f / grid;

    for (int s = 0; s < nshapes; s++) {
        const Shape *sh = &shapes[s];
        const int lm = sh->layer_mask;
        if (!lm) continue;
        float x0, y0, x1, y1;
        if (sh->kind == 0) {
            float cx = sh->p0, cy = sh->p1, hx = sh->p2, hy = sh->p3;
            x0 = cx - hx - r; y0 = cy - hy - r;
            x1 = cx + hx + r; y1 = cy + hy + r;
        } else if (sh->kind == 1) {
            float cx = sh->p0, cy = sh->p1, rr = sh->p2;
            x0 = cx - rr - r; y0 = cy - rr - r;
            x1 = cx + rr + r; y1 = cy + rr + r;
        } else {
            float ax = sh->p0, ay = sh->p1, bx = sh->p2, by = sh->p3, hw = sh->p4;
            x0 = (ax < bx ? ax : bx) - hw - r;
            y0 = (ay < by ? ay : by) - hw - r;
            x1 = (ax > bx ? ax : bx) + hw + r;
            y1 = (ay > by ? ay : by) + hw + r;
        }
        int i0 = clampi((int)floorf(x0 * inv_g) - 1, 0, nx);
        int i1 = clampi((int)floorf(x1 * inv_g) + 2, 0, nx);
        int j0 = clampi((int)floorf(y0 * inv_g) - 1, 0, ny);
        int j1 = clampi((int)floorf(y1 * inv_g) + 2, 0, ny);
        if (i0 >= i1 || j0 >= j1) continue;

        if (sh->kind == 0) {
            float cx = sh->p0, cy = sh->p1, hx = sh->p2, hy = sh->p3;
            for (int j = j0; j < j1; j++) {
                float dy = fabsf(j * grid - cy) - hy;
                if (dy < 0.0f) dy = 0.0f;
                float dy2 = dy * dy;
                if (dy2 >= r2) continue;
                int row = j * nx;
                for (int i = i0; i < i1; i++) {
                    float dx = fabsf(i * grid - cx) - hx;
                    if (dx < 0.0f) dx = 0.0f;
                    if (dx * dx + dy2 < r2) {
                        if (lm & 1) bl0[row + i] = 1;
                        if (lm & 2) bl1[row + i] = 1;
                    }
                }
            }
        } else if (sh->kind == 1) {
            float cx = sh->p0, cy = sh->p1, rr = sh->p2 + r;
            float rr2 = rr * rr;
            for (int j = j0; j < j1; j++) {
                float dy = j * grid - cy;
                float dy2 = dy * dy;
                if (dy2 >= rr2) continue;
                int row = j * nx;
                for (int i = i0; i < i1; i++) {
                    float dx = i * grid - cx;
                    if (dx * dx + dy2 < rr2) {
                        if (lm & 1) bl0[row + i] = 1;
                        if (lm & 2) bl1[row + i] = 1;
                    }
                }
            }
        } else {
            float ax = sh->p0, ay = sh->p1, bx = sh->p2, by = sh->p3;
            float rr = sh->p4 + r;
            float rr2 = rr * rr;
            float vx = bx - ax, vy = by - ay;
            float L2 = vx * vx + vy * vy;
            float invL2 = L2 > 0.0f ? 1.0f / L2 : 0.0f;
            for (int j = j0; j < j1; j++) {
                float py = j * grid;
                float ay_d = py - ay;
                int row = j * nx;
                for (int i = i0; i < i1; i++) {
                    float px = i * grid;
                    float ax_d = px - ax;
                    float t = (ax_d * vx + ay_d * vy) * invL2;
                    if (t < 0.0f) t = 0.0f;
                    else if (t > 1.0f) t = 1.0f;
                    float dx = ax_d - t * vx;
                    float dy = ay_d - t * vy;
                    if (dx * dx + dy * dy < rr2) {
                        if (lm & 1) bl0[row + i] = 1;
                        if (lm & 2) bl1[row + i] = 1;
                    }
                }
            }
        }
    }
}

void compute_octile_h(
    int nx, int ny,
    const int32_t *tpts, int ntpts,
    float hw, float *H
) {
    const int N = nx * ny;
    const float INF = 1e20f;
    const float D1 = 1.0f;
    const float D2 = 1.414f;

    if (ntpts <= 0) {
        memset(H, 0, (size_t)N * sizeof(float));
        return;
    }
    for (int k = 0; k < N; k++) H[k] = INF;
    for (int k = 0; k < ntpts; k++) {
        int ti = tpts[2 * k];
        int tj = tpts[2 * k + 1];
        if (ti >= 0 && ti < nx && tj >= 0 && tj < ny) {
            H[tj * nx + ti] = 0.0f;
        }
    }
    /* Forward pass */
    for (int j = 0; j < ny; j++) {
        int row = j * nx;
        int prev = (j - 1) * nx;
        for (int i = 0; i < nx; i++) {
            float v = H[row + i];
            if (i > 0) {
                float c = H[row + i - 1] + D1;
                if (c < v) v = c;
            }
            if (j > 0) {
                float c = H[prev + i] + D1;
                if (c < v) v = c;
                if (i > 0) {
                    float d = H[prev + i - 1] + D2;
                    if (d < v) v = d;
                }
                if (i + 1 < nx) {
                    float d = H[prev + i + 1] + D2;
                    if (d < v) v = d;
                }
            }
            H[row + i] = v;
        }
    }
    /* Backward pass */
    for (int j = ny - 1; j >= 0; j--) {
        int row = j * nx;
        int next = (j + 1) * nx;
        for (int i = nx - 1; i >= 0; i--) {
            float v = H[row + i];
            if (i + 1 < nx) {
                float c = H[row + i + 1] + D1;
                if (c < v) v = c;
            }
            if (j + 1 < ny) {
                float c = H[next + i] + D1;
                if (c < v) v = c;
                if (i + 1 < nx) {
                    float d = H[next + i + 1] + D2;
                    if (d < v) v = d;
                }
                if (i > 0) {
                    float d = H[next + i - 1] + D2;
                    if (d < v) v = d;
                }
            }
            H[row + i] = v;
        }
    }
    if (hw != 1.0f) {
        for (int k = 0; k < N; k++) H[k] *= hw;
    }
}

typedef struct {
    float f;
    float gc;
    int32_t state;
    int8_t pdir;
} HeapNode;

typedef struct {
    HeapNode *data;
    int size;
    int cap;
} MinHeap;

static inline void heap_push(MinHeap *h, HeapNode node) {
    if (h->size >= h->cap) {
        h->cap = h->cap ? h->cap * 2 : 65536;
        h->data = (HeapNode *)realloc(h->data, (size_t)h->cap * sizeof(HeapNode));
    }
    int idx = h->size++;
    while (idx > 0) {
        int p = (idx - 1) >> 1;
        if (h->data[p].f <= node.f) break;
        h->data[idx] = h->data[p];
        idx = p;
    }
    h->data[idx] = node;
}

static inline HeapNode heap_pop(MinHeap *h) {
    HeapNode top = h->data[0];
    HeapNode last = h->data[--h->size];
    int idx = 0, half = h->size >> 1;
    while (idx < half) {
        int l = (idx << 1) + 1;
        int r = l + 1;
        int best = (r < h->size && h->data[r].f < h->data[l].f) ? r : l;
        if (last.f <= h->data[best].f) break;
        h->data[idx] = h->data[best];
        idx = best;
    }
    if (h->size > 0) h->data[idx] = last;
    return top;
}

int astar_search(
    int nx, int ny,
    const uint8_t *bl0, const uint8_t *bl1,
    const uint8_t *vblock, const uint8_t *via_near,
    const uint8_t *tmask, const float *H,
    const int32_t *srcs, int nsrcs,
    int via_ok,
    int x0, int x1, int y0, int y1,
    int max_exp,
    int32_t *out_path, int max_path,
    int *out_expanded
) {
    static const int DI[8] = {1, -1, 0, 0, 1, 1, -1, -1};
    static const int DJ[8] = {0, 0, 1, -1, 1, -1, 1, -1};
    static const float DC[8] = {1.0f, 1.0f, 1.0f, 1.0f, 1.414f, 1.414f, 1.414f, 1.414f};
    static const float LCOST[2] = {1.0f, 1.15f};
    const float VIA_COST = 25.0f;
    const float TURN_PEN = 0.6f;

    const int N = nx * ny;
    const int N2 = 2 * N;
    const float INF = 1e30f;

    float *g = (float *)malloc((size_t)N2 * sizeof(float));
    int32_t *parent = (int32_t *)malloc((size_t)N2 * sizeof(int32_t));
    if (!g || !parent) {
        free(g); free(parent);
        return -2;
    }
    for (int k = 0; k < N2; k++) {
        g[k] = INF;
        parent[k] = -1;
    }

    MinHeap heap = {NULL, 0, 0};
    for (int k = 0; k < nsrcs; k++) {
        int L = srcs[3 * k];
        int i = srcs[3 * k + 1];
        int j = srcs[3 * k + 2];
        if (L < 0 || L > 1 || i < 0 || i >= nx || j < 0 || j >= ny) continue;
        int cell = j * nx + i;
        int st = L * N + cell;
        if (g[st] > 0.0f) {
            g[st] = 0.0f;
            parent[st] = -1;
            HeapNode n = {H ? H[cell] : 0.0f, 0.0f, st, -1};
            heap_push(&heap, n);
        }
    }

    int best = -1;
    int expanded = 0;
    const uint8_t *bls[2] = {bl0, bl1};

    while (heap.size > 0) {
        HeapNode cur = heap_pop(&heap);
        int st = cur.state;
        if (cur.gc > g[st]) continue;

        if (tmask[st]) {
            best = st;
            break;
        }
        expanded++;
        if (expanded > max_exp) break;

        int L = st >= N ? 1 : 0;
        int cell = st - L * N;
        int j = cell / nx;
        int i = cell - j * nx;
        const uint8_t *blL = bls[L];
        float lc = LCOST[L];

        for (int k = 0; k < 8; k++) {
            int ni = i + DI[k];
            int nj = j + DJ[k];
            if (ni < x0 || ni >= x1 || nj < y0 || nj >= y1) continue;
            int ncell = nj * nx + ni;
            if (blL[ncell]) continue;
            if (k >= 4 && (blL[j * nx + ni] || blL[nj * nx + i])) continue;

            float ng = cur.gc + DC[k] * lc + ((cur.pdir != -1 && cur.pdir != k) ? TURN_PEN : 0.0f);
            int nst = L * N + ncell;
            if (ng < g[nst]) {
                g[nst] = ng;
                parent[nst] = st;
                float nf = ng + (H ? H[ncell] : 0.0f);
                HeapNode nxt = {nf, ng, nst, (int8_t)k};
                heap_push(&heap, nxt);
            }
        }

        if (via_ok && !vblock[cell] && !bls[1 - L][cell] && !via_near[cell]) {
            int nst = (1 - L) * N + cell;
            float ng = cur.gc + VIA_COST;
            if (ng < g[nst]) {
                g[nst] = ng;
                parent[nst] = st;
                float nf = ng + (H ? H[cell] : 0.0f);
                HeapNode nxt = {nf, ng, nst, -1};
                heap_push(&heap, nxt);
            }
        }
    }

    if (out_expanded) *out_expanded = expanded;

    int len = 0;
    if (best != -1) {
        int s = best;
        while (s != -1) {
            len++;
            s = parent[s];
        }
        if (len > max_path) {
            len = -1;
        } else {
            s = best;
            for (int k = len - 1; k >= 0; k--) {
                int L = s >= N ? 1 : 0;
                int cell = s - L * N;
                int j = cell / nx;
                int i = cell - j * nx;
                out_path[3 * k] = L;
                out_path[3 * k + 1] = i;
                out_path[3 * k + 2] = j;
                s = parent[s];
            }
        }
    }

    free(heap.data);
    free(g);
    free(parent);
    return len;
}

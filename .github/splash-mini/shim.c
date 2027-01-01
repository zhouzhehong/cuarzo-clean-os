#define _GNU_SOURCE
/*
 * Cuarzo Clean OS - Plymouth-compatible boot splash ioctl/socket shim
 * 仅包含内核系统接口与 ioctl/mmap/socket 调用，结构体和宏全部取自官方内核头文件。
 * 上层状态机、协议分发、主题脚本解析与合成由 Rust 实现。
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/types.h>
#include <poll.h>
#include <drm/drm.h>
#include <drm/drm_mode.h>
#include <linux/fb.h>
#include <linux/kd.h>


static char cs_err_buf[512] = "none";
static void cs_set_err(const char *step, const char *path) {
    int e = errno;
    snprintf(cs_err_buf, sizeof(cs_err_buf), "%s (%s) failed: errno=%d (%s)", step, path ? path : "?", e, strerror(e));
}
const char* cs_last_error(void) {
    return cs_err_buf;
}

/* ---------------- DRM backend ---------------- */
typedef struct {
    int fd;
    uint32_t width;
    uint32_t height;
    uint32_t crtc_id;
    uint32_t connector_id;
    struct drm_mode_modeinfo mode;
    uint32_t handle[2];
    uint32_t fb_id[2];
    uint32_t pitch[2];
    uint64_t size[2];
    unsigned char *map[2];
    int front;
} CsDrm;

static int cs_drm_setup_pair(int fd, CsDrm *d) {
    for (int i = 0; i < 2; i++) {
        struct drm_mode_create_dumb cd;
        memset(&cd, 0, sizeof(cd));
        cd.width = d->width;
        cd.height = d->height;
        cd.bpp = 32;
        if (ioctl(fd, DRM_IOCTL_MODE_CREATE_DUMB, &cd) < 0) { cs_set_err("CREATE_DUMB", "card"); return -1; }
        d->handle[i] = cd.handle;
        d->pitch[i] = cd.pitch;
        d->size[i] = cd.size;

        struct drm_mode_map_dumb md;
        memset(&md, 0, sizeof(md));
        md.handle = cd.handle;
        if (ioctl(fd, DRM_IOCTL_MODE_MAP_DUMB, &md) < 0) { cs_set_err("MAP_DUMB", "card"); return -1; }
        void *p = mmap(NULL, d->size[i], PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)md.offset);
        if (p == MAP_FAILED) { cs_set_err("mmap dumb", "card"); return -1; }
        d->map[i] = (unsigned char *)p;
        memset(d->map[i], 0, d->size[i]);

        struct drm_mode_fb_cmd fb;
        memset(&fb, 0, sizeof(fb));
        fb.width = d->width;
        fb.height = d->height;
        fb.pitch = d->pitch[i];
        fb.bpp = 32;
        fb.depth = 24;
        fb.handle = cd.handle;
        if (ioctl(fd, DRM_IOCTL_MODE_ADDFB, &fb) < 0) { cs_set_err("ADDFB", "card"); return -1; }
        d->fb_id[i] = fb.fb_id;
    }
    return 0;
}

void* cs_drm_open_card(const char *path) {
    int fd = open(path, O_RDWR | O_CLOEXEC);
    if (fd < 0) { cs_set_err("open", path); return NULL; }

    if (ioctl(fd, DRM_IOCTL_SET_MASTER, 0) < 0) {
        /* First opener is master automatically on modern kernels; SET_MASTER may return EINVAL if already master. Not fatal. */
    }

    struct drm_mode_card_res res;
    memset(&res, 0, sizeof(res));
    if (ioctl(fd, DRM_IOCTL_MODE_GETRESOURCES, &res) < 0) {
        cs_set_err("GETRESOURCES#1", path);
        close(fd);
        return NULL;
    }
    if (res.count_connectors == 0 || res.count_crtcs == 0 || res.count_connectors > 64 || res.count_crtcs > 64) {
        snprintf(cs_err_buf, sizeof(cs_err_buf), "%s GETRESOURCES counts invalid: conns=%u crtcs=%u", path, res.count_connectors, res.count_crtcs);
        close(fd);
        return NULL;
    }

    uint32_t fb_ids[64] = {0};
    uint32_t conn_ids[64] = {0};
    uint32_t crtc_ids[64] = {0};
    uint32_t enc_ids_res[64] = {0};
    res.fb_id_ptr = (uint64_t)(uintptr_t)fb_ids;
    res.crtc_id_ptr = (uint64_t)(uintptr_t)crtc_ids;
    res.connector_id_ptr = (uint64_t)(uintptr_t)conn_ids;
    res.encoder_id_ptr = (uint64_t)(uintptr_t)enc_ids_res;
    res.count_fbs = 64;
    res.count_crtcs = 64;
    res.count_connectors = 64;
    res.count_encoders = 64;
    if (ioctl(fd, DRM_IOCTL_MODE_GETRESOURCES, &res) < 0) {
        cs_set_err("GETRESOURCES#2", path);
        close(fd);
        return NULL;
    }
    uint32_t nconn = res.count_connectors > 64 ? 64 : res.count_connectors;
    uint32_t ncrtc = res.count_crtcs > 64 ? 64 : res.count_crtcs;
    if (ncrtc == 0) {
        snprintf(cs_err_buf, sizeof(cs_err_buf), "%s zero crtcs after GETRESOURCES#2", path);
        close(fd);
        return NULL;
    }

    cs_set_err("no_connected_connector", path);
    for (uint32_t ci = 0; ci < nconn; ci++) {
        struct drm_mode_get_connector c0;
        memset(&c0, 0, sizeof(c0));
        c0.connector_id = conn_ids[ci];
        if (ioctl(fd, DRM_IOCTL_MODE_GETCONNECTOR, &c0) < 0) {
            cs_set_err("GETCONNECTOR#1", path);
            continue;
        }
        if (c0.connection != 1 /* DRM_MODE_CONNECTED */) {
            continue;
        }
        if (c0.count_modes == 0) {
            cs_set_err("connector_has_0_modes", path);
            continue;
        }

        struct drm_mode_modeinfo modes[128];
        uint32_t props[128];
        uint64_t prop_values[128];
        uint32_t enc_ids[64];
        memset(modes, 0, sizeof(modes));
        memset(props, 0, sizeof(props));
        memset(prop_values, 0, sizeof(prop_values));
        memset(enc_ids, 0, sizeof(enc_ids));

        struct drm_mode_get_connector c1;
        memset(&c1, 0, sizeof(c1));
        c1.connector_id = conn_ids[ci];
        c1.count_modes = 128;
        c1.modes_ptr = (uint64_t)(uintptr_t)modes;
        c1.count_props = 128;
        c1.props_ptr = (uint64_t)(uintptr_t)props;
        c1.prop_values_ptr = (uint64_t)(uintptr_t)prop_values;
        c1.count_encoders = 64;
        c1.encoders_ptr = (uint64_t)(uintptr_t)enc_ids;

        if (ioctl(fd, DRM_IOCTL_MODE_GETCONNECTOR, &c1) < 0) {
            cs_set_err("GETCONNECTOR#2(full)", path);
            continue;
        }
        if (c1.connection != 1 || c1.count_modes == 0) {
            cs_set_err("connector_disconnected_on_full", path);
            continue;
        }

        struct drm_mode_modeinfo mode = modes[0];

        /* Build candidate CRTC list */
        uint32_t cand_crtcs[64];
        int ncand = 0;

        uint32_t eids[64];
        int ne = 0;
        if (c1.encoder_id != 0) eids[ne++] = c1.encoder_id;
        for (uint32_t k = 0; k < c1.count_encoders && k < 64; k++) {
            if (enc_ids[k] != 0 && enc_ids[k] != c1.encoder_id && ne < 64) eids[ne++] = enc_ids[k];
        }

        for (int e = 0; e < ne; e++) {
            struct drm_mode_get_encoder enc;
            memset(&enc, 0, sizeof(enc));
            enc.encoder_id = eids[e];
            if (ioctl(fd, DRM_IOCTL_MODE_GETENCODER, &enc) < 0) continue;
            if (enc.crtc_id != 0) {
                int found = 0;
                for (int q = 0; q < ncand; q++) if (cand_crtcs[q] == enc.crtc_id) found = 1;
                if (!found && ncand < 64) cand_crtcs[ncand++] = enc.crtc_id;
            }
            for (uint32_t k = 0; k < ncrtc && k < 32; k++) {
                if (enc.possible_crtcs & (1u << k)) {
                    uint32_t cid = crtc_ids[k];
                    int found = 0;
                    for (int q = 0; q < ncand; q++) if (cand_crtcs[q] == cid) found = 1;
                    if (!found && ncand < 64) cand_crtcs[ncand++] = cid;
                }
            }
        }
        /* Fallback: if encoder list yielded nothing, try all crtcs */
        if (ncand == 0) {
            for (uint32_t k = 0; k < ncrtc && ncand < 64; k++) cand_crtcs[ncand++] = crtc_ids[k];
        }

        for (int q = 0; q < ncand; q++) {
            CsDrm *d = (CsDrm *)calloc(1, sizeof(CsDrm));
            if (!d) continue;
            d->fd = fd;
            d->width = mode.hdisplay;
            d->height = mode.vdisplay;
            d->crtc_id = cand_crtcs[q];
            d->connector_id = conn_ids[ci];
            d->mode = mode;
            d->front = 0;

            if (cs_drm_setup_pair(fd, d) == 0) {
                /* Test SETCRTC on buffer 0 to verify modeset works */
                struct drm_mode_crtc setc;
                memset(&setc, 0, sizeof(setc));
                setc.set_connectors_ptr = (uint64_t)(uintptr_t)&d->connector_id;
                setc.count_connectors = 1;
                setc.crtc_id = d->crtc_id;
                setc.fb_id = d->fb_id[0];
                setc.mode_valid = 1;
                setc.mode = d->mode;
                if (ioctl(fd, DRM_IOCTL_MODE_SETCRTC, &setc) == 0) {
                    d->front = 0;
                    snprintf(cs_err_buf, sizeof(cs_err_buf), "ok (%s crtc=%u conn=%u %ux%u)", path, d->crtc_id, d->connector_id, d->width, d->height);
                    return (void *)d;
                } else {
                    cs_set_err("SETCRTC", path);
                }
            }
            /* Cleanup failed attempt */
            for (int k = 0; k < 2; k++) {
                if (d->map[k] && d->map[k] != (unsigned char*)MAP_FAILED) munmap(d->map[k], d->size[k]);
                if (d->fb_id[k]) {
                    uint32_t fb = d->fb_id[k];
                    ioctl(fd, DRM_IOCTL_MODE_RMFB, &fb);
                }
                if (d->handle[k]) {
                    struct drm_mode_destroy_dumb dd;
                    memset(&dd, 0, sizeof(dd));
                    dd.handle = d->handle[k];
                    ioctl(fd, DRM_IOCTL_MODE_DESTROY_DUMB, &dd);
                }
            }
            free(d);
        }
    }

    { char tmp[300]; snprintf(tmp, sizeof(tmp), "%.290s", cs_err_buf); snprintf(cs_err_buf, sizeof(cs_err_buf), "no usable connector/crtc on %s (last: %s)", path, tmp); }
    close(fd);
    return NULL;
}

int cs_drm_dims(void *ctx, uint32_t *w, uint32_t *h) {
    if (!ctx) return -1;
    CsDrm *d = (CsDrm *)ctx;
    *w = d->width;
    *h = d->height;
    return 0;
}

unsigned char* cs_drm_back_buffer(void *ctx, uint32_t *pitch_out, uint64_t *size_out) {
    if (!ctx) return NULL;
    CsDrm *d = (CsDrm *)ctx;
    int back = 1 - d->front;
    *pitch_out = d->pitch[back];
    *size_out = d->size[back];
    return d->map[back];
}

int cs_drm_flip(void *ctx) {
    if (!ctx) return -1;
    CsDrm *d = (CsDrm *)ctx;
    int back = 1 - d->front;

    /* Prefer page flip (avoids full modeset on i915); fall back to SETCRTC */
    struct drm_mode_crtc_page_flip pf;
    memset(&pf, 0, sizeof(pf));
    pf.crtc_id = d->crtc_id;
    pf.fb_id = d->fb_id[back];
    pf.flags = 0; /* blocking page flip to vblank */
    pf.user_data = 0;
    if (ioctl(d->fd, DRM_IOCTL_MODE_PAGE_FLIP, &pf) == 0) {
        d->front = back;
        return 0;
    }

    struct drm_mode_crtc setc;
    memset(&setc, 0, sizeof(setc));
    setc.set_connectors_ptr = (uint64_t)(uintptr_t)&d->connector_id;
    setc.count_connectors = 1;
    setc.crtc_id = d->crtc_id;
    setc.fb_id = d->fb_id[back];
    setc.mode_valid = 1;
    setc.mode = d->mode;
    if (ioctl(d->fd, DRM_IOCTL_MODE_SETCRTC, &setc) < 0) { cs_set_err("flip SETCRTC", "drm"); return -1; }
    d->front = back;
    return 0;
}

void cs_drm_destroy(void *ctx, int black_screen) {
    if (!ctx) return;
    CsDrm *d = (CsDrm *)ctx;
    if (black_screen) {
        for (int k = 0; k < 2; k++) {
            if (d->map[k]) memset(d->map[k], 0, d->size[k]);
        }
        struct drm_mode_crtc setc;
        memset(&setc, 0, sizeof(setc));
        setc.set_connectors_ptr = (uint64_t)(uintptr_t)&d->connector_id;
        setc.count_connectors = 1;
        setc.crtc_id = d->crtc_id;
        setc.fb_id = d->fb_id[0];
        setc.mode_valid = 1;
        setc.mode = d->mode;
        ioctl(d->fd, DRM_IOCTL_MODE_SETCRTC, &setc);
    }
    for (int k = 0; k < 2; k++) {
        if (d->map[k]) munmap(d->map[k], d->size[k]);
        if (d->fb_id[k]) {
            uint32_t fb = d->fb_id[k];
            ioctl(fd, DRM_IOCTL_MODE_RMFB, &fb);
        }
        if (d->handle[k]) {
            struct drm_mode_destroy_dumb dd;
            memset(&dd, 0, sizeof(dd));
            dd.handle = d->handle[k];
            ioctl(d->fd, DRM_IOCTL_MODE_DESTROY_DUMB, &dd);
        }
    }
    close(d->fd);
    free(d);
}

/* ---------------- fb0 fallback ---------------- */
typedef struct {
    int fd;
    unsigned char *map;
    uint64_t map_len;
    struct fb_fix_screeninfo fix;
    struct fb_var_screeninfo var;
} CsFb;

void* cs_fb_open(void) {
    int fd = open("/dev/fb0", O_RDWR | O_CLOEXEC);
    if (fd < 0) { cs_set_err("open", "/dev/fb0"); return NULL; }
    CsFb *f = (CsFb *)calloc(1, sizeof(CsFb));
    if (!f) { close(fd); return NULL; }
    f->fd = fd;
    if (ioctl(fd, FBIOGET_FSCREENINFO, &f->fix) < 0 || ioctl(fd, FBIOGET_VSCREENINFO, &f->var) < 0) {
        cs_set_err("FBIOGET", "/dev/fb0"); close(fd); free(f); return NULL;
    }
    if (f->fix.type != FB_TYPE_PACKED_PIXELS) { close(fd); free(f); return NULL; }
    uint32_t bpp = f->var.bits_per_pixel;
    if (bpp != 32 && bpp != 24) { close(fd); free(f); return NULL; }
    f->map_len = (uint64_t)f->fix.line_length * f->var.yres_virtual;
    if (f->map_len < (uint64_t)f->fix.smem_len) f->map_len = f->fix.smem_len;
    f->map = (unsigned char *)mmap(NULL, f->map_len, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (f->map == MAP_FAILED) { cs_set_err("mmap fb0", "/dev/fb0"); close(fd); free(f); return NULL; }
    return (void *)f;
}

int cs_fb_dims(void *ctx, uint32_t *w, uint32_t *h) {
    if (!ctx) return -1;
    CsFb *f = (CsFb *)ctx;
    *w = f->var.xres;
    *h = f->var.yres;
    return 0;
}

int cs_fb_blit_bgra32(void *ctx, const uint32_t *src) {
    if (!ctx || !src) return -1;
    CsFb *f = (CsFb *)ctx;
    uint32_t w = f->var.xres, h = f->var.yres;
    uint32_t line = f->fix.line_length;
    uint32_t bpp = f->var.bits_per_pixel / 8;
    uint32_t rs = f->var.red.offset, gs = f->var.green.offset, bs = f->var.blue.offset;
    for (uint32_t y = 0; y < h; y++) {
        uint64_t row_off = (uint64_t)y * line;
        if (row_off + (uint64_t)w * bpp > f->map_len) break;
        unsigned char *dst = f->map + row_off;
        for (uint32_t x = 0; x < w; x++) {
            uint32_t px = src[y * w + x];
            uint32_t b = px & 0xff;
            uint32_t g = (px >> 8) & 0xff;
            uint32_t r = (px >> 16) & 0xff;
            uint32_t out = (r << rs) | (g << gs) | (b << bs);
            if (bpp == 4) {
                ((uint32_t *)dst)[x] = out;
            } else {
                dst[x * 3 + 0] = (unsigned char)(out & 0xff);
                dst[x * 3 + 1] = (unsigned char)((out >> 8) & 0xff);
                dst[x * 3 + 2] = (unsigned char)((out >> 16) & 0xff);
            }
        }
    }
    return 0;
}

void cs_fb_destroy(void *ctx, int black_screen) {
    if (!ctx) return;
    CsFb *f = (CsFb *)ctx;
    if (black_screen) {
        uint64_t total = (uint64_t)f->var.xres * f->var.yres;
        uint32_t *tmp = (uint32_t *)calloc(total, sizeof(uint32_t));
        if (tmp) {
            cs_fb_blit_bgra32(f, tmp);
            free(tmp);
        }
    }
    munmap(f->map, f->map_len);
    close(f->fd);
    free(f);
}

/* ---------------- VT mode (KD_GRAPHICS / KD_TEXT) ---------------- */
int cs_vt_open_set(int graphics) {
    int fd = open("/dev/tty0", O_RDWR | O_CLOEXEC);
    if (fd < 0) fd = open("/dev/tty1", O_RDWR | O_CLOEXEC);
    if (fd < 0) { cs_set_err("open vt", "/dev/tty0"); return -1; }
    ioctl(fd, KDSETMODE, graphics ? KD_GRAPHICS : KD_TEXT);
    return fd;
}

void cs_vt_restore_close(int fd) {
    if (fd >= 0) {
        ioctl(fd, KDSETMODE, KD_TEXT);
        close(fd);
    }
}

/* ---------------- Abstract unix socket (trimmed abstract per ply-utils.c) ---------------- */
static socklen_t cs_ply_sockaddr(struct sockaddr_un *addr) {
    memset(addr, 0, sizeof(*addr));
    addr->sun_family = AF_UNIX;
    /* PLY_BOOT_PROTOCOL_TRIMMED_ABSTRACT_SOCKET_PATH = "/org/freedesktop/plymouthd" */
    const char *path = "/org/freedesktop/plymouthd";
    size_t n = strlen(path);
    memcpy(addr->sun_path + 1, path, n);
    /* offsetof(sockaddr_un, sun_path) == 2 */
    return (socklen_t)(2 + 1 + n);
}

int cs_ply_socket_listen(void) {
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_un addr;
    socklen_t len = cs_ply_sockaddr(&addr);
    if (bind(fd, (struct sockaddr *)&addr, len) < 0) {
        close(fd);
        return -1;
    }
    if (listen(fd, 128) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

int cs_ply_socket_accept(int lfd) {
    int fd = accept4(lfd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
    return fd;
}

long cs_ply_peer_uid(int fd) {
    struct ucred cred;
    socklen_t len = sizeof(cred);
    if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &cred, &len) < 0) return -1;
    return (long)cred.uid;
}

int cs_ply_read(int fd, unsigned char *buf, int max_len) {
    ssize_t n = read(fd, buf, (size_t)max_len);
    if (n > 0) return (int)n;
    if (n == 0) return 0; /* EOF */
    if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) return -2;
    return -1;
}

int cs_ply_write_all(int fd, const unsigned char *buf, int len) {
    int off = 0;
    int tries = 0;
    while (off < len && tries < 50) {
        ssize_t n = write(fd, buf + off, (size_t)(len - off));
        if (n > 0) {
            off += (int)n;
        } else if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)) {
            usleep(1000);
            tries++;
        } else {
            return -1;
        }
    }
    return off == len ? 0 : -1;
}

void cs_ply_close(int fd) {
    if (fd >= 0) close(fd);
}

/* poll wrapper so Rust doesn't need struct pollfd layout */
int cs_poll_fds(int listen_fd, const int *client_fds, int nclients, int timeout_ms, unsigned char *ready_flags) {
    struct pollfd pfds[258];
    int map_idx[258];
    int total = 0;
    if (listen_fd >= 0) {
        pfds[total].fd = listen_fd;
        pfds[total].events = POLLIN;
        pfds[total].revents = 0;
        map_idx[total] = -1;
        total++;
    }
    for (int i = 0; i < nclients && i < 256; i++) {
        if (client_fds[i] >= 0) {
            pfds[total].fd = client_fds[i];
            pfds[total].events = POLLIN | POLLHUP | POLLERR;
            pfds[total].revents = 0;
            map_idx[total] = i;
            total++;
        }
    }
    int rc = poll(pfds, (nfds_t)total, timeout_ms);
    for (int i = 0; i < nclients; i++) ready_flags[i] = 0;
    if (rc <= 0) return listen_fd >= 0 ? (0) : -1;
    int l_ready = 0;
    for (int k = 0; k < total; k++) {
        if (pfds[k].revents & (POLLIN | POLLHUP | POLLERR)) {
            if (map_idx[k] < 0) l_ready = 1;
            else ready_flags[map_idx[k]] = 1;
        }
    }
    return l_ready;
}

/*
 * Cuarzo QoS Engine - Apple-inspired Quality-of-Service scheduler for Linux.
 * Pure C, zero heap allocation (all static/bounded arrays), tiny RSS footprint.
 *
 * Four QoS tiers mapped to native Linux scheduler primitives:
 *   TIER_UI          -> SCHED_OTHER, nice -10, io best-effort 0, oom_score_adj -700
 *                       (compositor, shell UI, pipewire audio)
 *   TIER_INTERACTIVE -> SCHED_OTHER, nice 0 (on transition), normal io, oom 0
 *                       (browser & web content procs, terminal & its children, editors)
 *   TIER_BG_BATCH    -> SCHED_BATCH, nice 12 (19 under CPU PSI pressure), io BE 7, oom +200
 *                       (non-interactive apt/dpkg - never throttles user-run terminal apt)
 *   TIER_BG_IDLE     -> SCHED_IDLE, nice 19, io IDLE, oom +200
 *                       (pure batch indexing / trim jobs: runs only when foreground idle)
 *
 * PSI pressure (proc pressure interface) adaptively escalates background throttling.
 * Two modes: "elastic" (default Apple-style priority/weight QoS) and "ui-core"
 * (pins UI to ui_cpus and background jobs to bg_cpus).
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <ctype.h>
#include <dirent.h>
#include <unistd.h>
#include <fcntl.h>
#include <errno.h>
#include <signal.h>
#include <sched.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <sys/types.h>

#define MAX_PROCS 4096
#define NAME_LEN  64
#define MAX_LIST  128

enum {
    TIER_OTHER = 0,
    TIER_BG_IDLE = 1,
    TIER_BG_BATCH = 2,
    TIER_INTERACTIVE = 3,
    TIER_UI = 4
};

#define IOPRIO_WHO_PROCESS 1
#define IOPRIO_CLASS_NONE 0
#define IOPRIO_CLASS_BE   2
#define IOPRIO_CLASS_IDLE 3
#define IOPRIO_SHIFT      13

typedef struct {
    char items[MAX_LIST][NAME_LEN];
    int count;
} NameList;

typedef struct {
    pid_t pid;
    pid_t ppid;
    char comm[NAME_LEN];
} Proc;

typedef struct {
    pid_t pid;
    char comm[NAME_LEN];
    int tier;
} PrevEntry;

typedef struct {
    NameList ui;
    NameList fg;
    NameList bg_idle;
    NameList bg_batch;
    char mode[32];       /* "elastic" or "ui-core" */
    char ui_cpus[128];   /* e.g. "0,2" */
    char bg_cpus[128];   /* e.g. "1,3" */
    double cpu_psi_thresh;
    double mem_psi_thresh;
} Cfg;

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int sig) { (void)sig; g_stop = 1; }

static void trim_inplace(char *s) {
    if (!s) return;
    size_t n = strlen(s);
    while (n > 0 && isspace((unsigned char)s[n - 1])) s[--n] = '\0';
    size_t i = 0;
    while (s[i] && isspace((unsigned char)s[i])) i++;
    if (i > 0) memmove(s, s + i, strlen(s + i) + 1);
}

/* Linux /proc/<pid>/stat comm is capped at 15 chars (TASK_COMM_LEN=16). */
static int comm_matches(const char *comm, const char *pattern) {
    if (!comm || !pattern || !comm[0] || !pattern[0]) return 0;
    if (strcmp(comm, pattern) == 0) return 1;
    size_t clen = strlen(comm);
    if (clen >= 12 && strlen(pattern) > clen && strncmp(comm, pattern, clen) == 0) return 1;
    return 0;
}

static int list_add(NameList *l, const char *name) {
    if (!l || !name || !name[0] || l->count >= MAX_LIST) return 0;
    for (int i = 0; i < l->count; i++) {
        if (strcmp(l->items[i], name) == 0) return 1;
    }
    size_t n = strlen(name);
    if (n >= NAME_LEN) n = NAME_LEN - 1;
    memcpy(l->items[l->count], name, n);
    l->items[l->count][n] = '\0';
    l->count++;
    return 1;
}

static int in_list(const NameList *l, const char *comm) {
    if (!l || !comm) return 0;
    for (int i = 0; i < l->count; i++) {
        if (comm_matches(comm, l->items[i])) return 1;
    }
    return 0;
}

static void add_csv_defaults(NameList *l, const char *csv) {
    char tmp[1024];
    snprintf(tmp, sizeof(tmp), "%s", csv);
    char *save = NULL;
    char *tok = strtok_r(tmp, " ,", &save);
    while (tok) {
        list_add(l, tok);
        tok = strtok_r(NULL, " ,", &save);
    }
}

static void load_list_file(const char *path, NameList *out) {
    FILE *f = fopen(path, "r");
    if (!f) return; /* keep built-in defaults when file absent */
    out->count = 0;
    char line[256];
    while (fgets(line, sizeof(line), f)) {
        trim_inplace(line);
        if (!line[0] || line[0] == '#') continue;
        list_add(out, line);
    }
    fclose(f);
}

static void cfg_defaults(Cfg *c) {
    memset(c, 0, sizeof(*c));
    snprintf(c->mode, sizeof(c->mode), "elastic");
    snprintf(c->ui_cpus, sizeof(c->ui_cpus), "0,2");
    snprintf(c->bg_cpus, sizeof(c->bg_cpus), "1,3");
    c->cpu_psi_thresh = 25.0;
    c->mem_psi_thresh = 3.0;
    add_csv_defaults(&c->ui, "cz-crystals cz-shelf cz-firmament cz-desk cz-launchpad cz-gazette pipewire wireplumber pipewire-pulse");
    add_csv_defaults(&c->fg, "cz-voyager WPEWebProcess WPENetworkProcess WebKitWebProcess WebKitNetworkProcess foot mousepad xfce4-taskmanager");
    add_csv_defaults(&c->bg_idle, "updatedb mandb fstrim mlocate");
    add_csv_defaults(&c->bg_batch, "apt apt-get dpkg dpkg-deb unattended-upgrade packagekitd");
}

static void cfg_load(Cfg *c) {
    cfg_defaults(c);
    load_list_file("/etc/cuarzo-qos/ui.list", &c->ui);
    load_list_file("/etc/cuarzo-qos/foreground.list", &c->fg);
    load_list_file("/etc/cuarzo-qos/background_idle.list", &c->bg_idle);
    load_list_file("/etc/cuarzo-qos/background_batch.list", &c->bg_batch);

    FILE *f = fopen("/etc/cuarzo-qos/qos.conf", "r");
    if (!f) return;
    char line[256];
    while (fgets(line, sizeof(line), f)) {
        trim_inplace(line);
        if (!line[0] || line[0] == '#') continue;
        char *eq = strchr(line, '=');
        if (!eq) continue;
        *eq = '\0';
        char *k = line, *v = eq + 1;
        trim_inplace(k);
        trim_inplace(v);
        if (strcmp(k, "mode") == 0) {
            if (strcmp(v, "elastic") == 0 || strcmp(v, "ui-core") == 0)
                snprintf(c->mode, sizeof(c->mode), "%s", v);
        } else if (strcmp(k, "ui_cpus") == 0 && v[0]) {
            snprintf(c->ui_cpus, sizeof(c->ui_cpus), "%s", v);
        } else if (strcmp(k, "bg_cpus") == 0 && v[0]) {
            snprintf(c->bg_cpus, sizeof(c->bg_cpus), "%s", v);
        } else if (strcmp(k, "cpu_psi_threshold") == 0) {
            double d = atof(v);
            if (d > 0.0 && d < 100.0) c->cpu_psi_thresh = d;
        } else if (strcmp(k, "mem_psi_threshold") == 0) {
            double d = atof(v);
            if (d >= 0.0 && d < 100.0) c->mem_psi_thresh = d;
        }
    }
    fclose(f);
}

static int parse_cpu_list(const char *s, cpu_set_t *set) {
    if (!s || !set) return 0;
    CPU_ZERO(set);
    int count = 0;
    char tmp[128];
    snprintf(tmp, sizeof(tmp), "%s", s);
    char *save = NULL;
    char *tok = strtok_r(tmp, " ,", &save);
    while (tok) {
        char *end = NULL;
        long v = strtol(tok, &end, 10);
        if (end && *end == '\0' && v >= 0 && v < CPU_SETSIZE) {
            CPU_SET((int)v, set);
            count++;
        }
        tok = strtok_r(NULL, " ,", &save);
    }
    return count;
}

static int scan_procs(Proc *procs, int maxp) {
    DIR *d = opendir("/proc");
    if (!d) return 0;
    int n = 0;
    struct dirent *de;
    while ((de = readdir(d)) != NULL && n < maxp) {
        if (!isdigit((unsigned char)de->d_name[0])) continue;
        char *endp = NULL;
        long pid_l = strtol(de->d_name, &endp, 10);
        if (!endp || *endp != '\0' || pid_l <= 0 || pid_l > 4194304) continue;
        char path[64];
        snprintf(path, sizeof(path), "/proc/%ld/stat", pid_l);
        int fd = open(path, O_RDONLY | O_CLOEXEC);
        if (fd < 0) continue;
        char buf[1024];
        ssize_t r = read(fd, buf, sizeof(buf) - 1);
        close(fd);
        if (r <= 0) continue;
        buf[r] = '\0';
        char *lp = strchr(buf, '(');
        char *rp = strrchr(buf, ')');
        if (!lp || !rp || rp <= lp + 1 || rp[1] != ' ') continue;
        int clen = (int)(rp - (lp + 1));
        if (clen <= 0) continue;
        if (clen >= NAME_LEN) clen = NAME_LEN - 1;
        int ppid = 0;
        char state = 0;
        if (sscanf(rp + 2, "%c %d", &state, &ppid) != 2) continue;
        procs[n].pid = (pid_t)pid_l;
        procs[n].ppid = (pid_t)ppid;
        memcpy(procs[n].comm, lp + 1, clen);
        procs[n].comm[clen] = '\0';
        n++;
    }
    closedir(d);
    return n;
}

static int has_terminal_ancestor(int idx, const Proc *procs, int n) {
    pid_t cur_ppid = procs[idx].ppid;
    for (int hop = 0; hop < 12 && cur_ppid > 1; hop++) {
        int found = -1;
        for (int j = 0; j < n; j++) {
            if (procs[j].pid == cur_ppid) { found = j; break; }
        }
        if (found < 0) break;
        if (comm_matches(procs[found].comm, "foot") ||
            comm_matches(procs[found].comm, "tmux") ||
            comm_matches(procs[found].comm, "screen")) {
            return 1;
        }
        if (procs[found].ppid == cur_ppid) break; /* cycle guard */
        cur_ppid = procs[found].ppid;
    }
    return 0;
}

static int classify_proc(const Proc *p, int in_anc, const Cfg *c) {
    if (in_list(&c->ui, p->comm)) return TIER_UI;
    if (in_list(&c->bg_idle, p->comm)) return TIER_BG_IDLE;
    if (in_list(&c->fg, p->comm)) return TIER_INTERACTIVE;
    if (in_anc) return TIER_INTERACTIVE; /* interactive terminal children first */
    if (in_list(&c->bg_batch, p->comm)) return TIER_BG_BATCH;
    return TIER_OTHER;
}

static int read_int_file(const char *path, int *out) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    char b[32];
    ssize_t r = read(fd, b, sizeof(b) - 1);
    close(fd);
    if (r <= 0) return 0;
    b[r] = '\0';
    *out = atoi(b);
    return 1;
}

static void write_oom_adj(pid_t pid, int val) {
    char path[64];
    snprintf(path, sizeof(path), "/proc/%d/oom_score_adj", (int)pid);
    int cur = 0;
    if (read_int_file(path, &cur) && cur == val) return;
    int fd = open(path, O_WRONLY | O_CLOEXEC);
    if (fd < 0) return;
    char b[16];
    int n = snprintf(b, sizeof(b), "%d", val);
    if (n > 0) {
        ssize_t w = write(fd, b, (size_t)n);
        (void)w;
    }
    close(fd);
}

static void set_io_prio(pid_t pid, int cls, int data) {
    unsigned int prio = ((unsigned int)cls << IOPRIO_SHIFT) | ((unsigned int)data & 8191U);
    (void)syscall(SYS_ioprio_set, IOPRIO_WHO_PROCESS, (int)pid, (int)prio);
}

static void set_policy(pid_t pid, int policy, int nice_val) {
    struct sched_param sp;
    memset(&sp, 0, sizeof(sp));
    (void)sched_setscheduler(pid, policy, &sp);
    (void)setpriority(PRIO_PROCESS, (int)pid, nice_val);
}

static int prev_find(const PrevEntry *prev, int np, pid_t pid, const char *comm) {
    for (int i = 0; i < np; i++) {
        if (prev[i].pid == pid && strcmp(prev[i].comm, comm) == 0) return prev[i].tier;
    }
    return -1; /* -1 means we did not previously manage this process */
}

static void restore_default(pid_t pid, int do_affinity, int ncpu) {
    set_policy(pid, SCHED_OTHER, 0);
    set_io_prio(pid, IOPRIO_CLASS_NONE, 0);
    write_oom_adj(pid, 0);
    if (do_affinity && ncpu > 0) {
        cpu_set_t all;
        CPU_ZERO(&all);
        for (int c = 0; c < ncpu && c < CPU_SETSIZE; c++) CPU_SET(c, &all);
        (void)sched_setaffinity(pid, sizeof(all), &all);
    }
}

static int run_pass(Cfg *c, PrevEntry *prev, int *pnp, int apply, int mode_changed) {
    static Proc procs[MAX_PROCS];
    static PrevEntry next_prev[MAX_PROCS];
    int n = scan_procs(procs, MAX_PROCS);
    int np_next = 0;
    int cnt_ui = 0, cnt_fg = 0, cnt_bgi = 0, cnt_bgb = 0;

    double cpu_psi = 0.0, mem_psi = 0.0, io_psi = 0.0;
    FILE *f;
    char ln[256];
    if ((f = fopen("/proc/pressure/cpu", "r")) != NULL) {
        if (fgets(ln, sizeof(ln), f)) { char *p = strstr(ln, "avg10="); if (p) cpu_psi = atof(p + 6); }
        fclose(f);
    }
    if ((f = fopen("/proc/pressure/memory", "r")) != NULL) {
        if (fgets(ln, sizeof(ln), f)) { char *p = strstr(ln, "avg10="); if (p) mem_psi = atof(p + 6); }
        fclose(f);
    }
    if ((f = fopen("/proc/pressure/io", "r")) != NULL) {
        if (fgets(ln, sizeof(ln), f)) { char *p = strstr(ln, "avg10="); if (p) io_psi = atof(p + 6); }
        fclose(f);
    }

    int psi_cpu_high = (cpu_psi >= c->cpu_psi_thresh) ? 1 : 0;
    int psi_mem_high = (mem_psi >= c->mem_psi_thresh) ? 1 : 0;
    int ui_core_mode = (strcmp(c->mode, "ui-core") == 0) ? 1 : 0;
    int ncpu = (int)sysconf(_SC_NPROCESSORS_CONF);
    if (ncpu <= 0) ncpu = 4;

    cpu_set_t ui_set, bg_set, all_set;
    CPU_ZERO(&ui_set); CPU_ZERO(&bg_set); CPU_ZERO(&all_set);
    int have_ui_set = (parse_cpu_list(c->ui_cpus, &ui_set) > 0);
    int have_bg_set = (parse_cpu_list(c->bg_cpus, &bg_set) > 0);
    for (int cidx = 0; cidx < ncpu && cidx < CPU_SETSIZE; cidx++) CPU_SET(cidx, &all_set);

    pid_t self = getpid();

    if (apply) {
        for (int k = 0; k < *pnp; k++) {
            for (int j = 0; j < n; j++) {
                if (procs[j].pid == prev[k].pid && strcmp(procs[j].comm, prev[k].comm) == 0) {
                    int anc = has_terminal_ancestor(j, procs, n);
                    int tier_now = classify_proc(&procs[j], anc, c);
                    if (tier_now == TIER_OTHER) restore_default(procs[j].pid, ui_core_mode, ncpu);
                    break;
                }
            }
        }
    }

    for (int i = 0; i < n; i++) {
        Proc *p = &procs[i];
        if (p->pid <= 1 || p->pid == self) continue;
        int anc = has_terminal_ancestor(i, procs, n);
        int tier = classify_proc(p, anc, c);
        int old_tier = prev_find(prev, *pnp, p->pid, p->comm);
        int changed = (old_tier != tier);
        pid_t pid = p->pid;

        switch (tier) {
        case TIER_UI:
            cnt_ui++;
            if (comm_matches(p->comm, "pipewire") || comm_matches(p->comm, "wireplumber")) {
                /* rtkit manages PipeWire audio thread RT policies; only shield from OOM */
                write_oom_adj(pid, -500);
            } else {
                set_policy(pid, SCHED_OTHER, -10);
                set_io_prio(pid, IOPRIO_CLASS_BE, 0);
                write_oom_adj(pid, -700);
            }
            if (apply) {
                if (mode_changed) (void)sched_setaffinity(pid, sizeof(all_set), &all_set);
                if (ui_core_mode && have_ui_set) {
                    (void)sched_setaffinity(pid, sizeof(ui_set), &ui_set);
                }
            }
            break;
        case TIER_INTERACTIVE:
            cnt_fg++;
            if (apply && (changed || old_tier == TIER_BG_IDLE || old_tier == TIER_BG_BATCH)) {
                int v = (comm_matches(p->comm, "cz-voyager")) ? -200 : 0;
                restore_default(pid, ui_core_mode || mode_changed, ncpu);
                write_oom_adj(pid, v);
            } else if (apply && mode_changed) {
                (void)sched_setaffinity(pid, sizeof(all_set), &all_set);
            }
            break;
        case TIER_BG_BATCH:
            cnt_bgb++;
            if (apply) {
                set_policy(pid, SCHED_BATCH, psi_cpu_high ? 19 : 12);
                set_io_prio(pid, IOPRIO_CLASS_BE, 7);
                write_oom_adj(pid, psi_mem_high ? 400 : 200);
                if (ui_core_mode && have_bg_set) (void)sched_setaffinity(pid, sizeof(bg_set), &bg_set);
            }
            break;
        case TIER_BG_IDLE:
            cnt_bgi++;
            if (apply) {
                set_policy(pid, SCHED_IDLE, 19);
                set_io_prio(pid, IOPRIO_CLASS_IDLE, 0);
                write_oom_adj(pid, psi_mem_high ? 400 : 200);
                if (ui_core_mode && have_bg_set) (void)sched_setaffinity(pid, sizeof(bg_set), &bg_set);
            }
            break;
        default:
            break;
        }

        if (tier != TIER_OTHER && apply && np_next < MAX_PROCS) {
            next_prev[np_next].pid = pid;
            next_prev[np_next].tier = tier;
            snprintf(next_prev[np_next].comm, sizeof(next_prev[np_next].comm), "%s", p->comm);
            np_next++;
        }
    }

    if (apply) {
        memcpy(prev, next_prev, sizeof(PrevEntry) * (size_t)np_next);
        *pnp = np_next;
    }

    printf("QOS_STAT mode=%s ui=%d fg=%d bg_batch=%d bg_idle=%d psi_cpu=%.1f psi_mem=%.1f psi_io=%.1f\n",
           c->mode, cnt_ui, cnt_fg, cnt_bgb, cnt_bgi, cpu_psi, mem_psi, io_psi);
    fflush(stdout);
    return n;
}

static int selftest(void) {
    Cfg c;
    cfg_defaults(&c);
    struct { const char *comm; int anc; int expect; } cases[] = {
        {"cz-crystals", 0, TIER_UI},
        {"pipewire", 0, TIER_UI},
        {"cz-voyager", 0, TIER_INTERACTIVE},
        {"WPEWebProces", 0, TIER_INTERACTIVE}, /* 15-char truncated comm */
        {"WPENetworkPro", 0, TIER_INTERACTIVE}, /* 15-char truncated comm */
        {"updatedb", 0, TIER_BG_IDLE},
        {"apt", 0, TIER_BG_BATCH},             /* system auto-update -> background */
        {"apt", 1, TIER_INTERACTIVE},          /* user typed apt in terminal -> foreground */
        {"bash", 1, TIER_INTERACTIVE},         /* terminal child shell */
        {"unattended-upgr", 0, TIER_BG_BATCH}, /* 15-char truncated comm */
        {"randomuserapp", 0, TIER_OTHER}
    };
    int total = (int)(sizeof(cases) / sizeof(cases[0]));
    int pass = 0;
    for (int i = 0; i < total; i++) {
        Proc p;
        memset(&p, 0, sizeof(p));
        snprintf(p.comm, sizeof(p.comm), "%s", cases[i].comm);
        int got = classify_proc(&p, cases[i].anc, &c);
        if (got == cases[i].expect) pass++;
        else fprintf(stderr, "selftest fail case %d comm=%s got=%d expect=%d\n", i, p.comm, got, cases[i].expect);
    }
    cpu_set_t s;
    if (parse_cpu_list("0,2", &s) == 2 && CPU_ISSET(0, &s) && CPU_ISSET(2, &s) && !CPU_ISSET(1, &s)) pass++;
    else fprintf(stderr, "selftest fail cpu list parse\n");
    int all = total + 1;
    if (pass == all) {
        printf("CUARZO_QOS_SELFTEST_PASS (%d/%d)\n", pass, all);
        return 0;
    }
    printf("CUARZO_QOS_SELFTEST_FAIL (%d/%d)\n", pass, all);
    return 1;
}

int main(int argc, char **argv) {
    Cfg cfg;
    cfg_load(&cfg);

    if (argc > 1 && strcmp(argv[1], "--selftest") == 0) {
        return selftest();
    }

    PrevEntry prev[MAX_PROCS];
    memset(prev, 0, sizeof(prev));
    int pnp = 0;

    if (argc > 1 && strcmp(argv[1], "--dry-run") == 0) {
        int total = run_pass(&cfg, prev, &pnp, 0, 0);
        printf("CUARZO_QOS_DRYRUN_OK scanned=%d\n", total);
        return 0;
    }

    /* Daemon mode */
    setpriority(PRIO_PROCESS, 0, -5);
    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);

    int ncpu = (int)sysconf(_SC_NPROCESSORS_CONF);
    if (ncpu <= 0) ncpu = 4;

    printf("cuarzo-qosd started, mode=%s\n", cfg.mode);
    fflush(stdout);
    int loop = 0;
    int mode_changed = 0;
    while (!g_stop) {
        run_pass(&cfg, prev, &pnp, 1, mode_changed);
        mode_changed = 0;
        /* Reload config every 30s; switching mode resets prior affinity cleanly */
        if (++loop % 15 == 0) {
            Cfg fresh;
            cfg_load(&fresh);
            if (strcmp(fresh.mode, cfg.mode) != 0) {
                for (int k = 0; k < pnp; k++) restore_default(prev[k].pid, 1, ncpu);
                pnp = 0;
                mode_changed = 1;
            }
            cfg = fresh;
        }
        for (int s = 0; s < 20 && !g_stop; s++) usleep(100000); /* 2s responsive sleep */
    }

    /* Restore tracked processes to defaults on clean shutdown */
    for (int k = 0; k < pnp; k++) restore_default(prev[k].pid, 1, ncpu);
    printf("cuarzo-qosd stopped cleanly\n");
    fflush(stdout);
    return 0;
}

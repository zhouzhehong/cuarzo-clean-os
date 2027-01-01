#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/un.h>

static int connect_ply(void) {
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) { perror("socket"); return -1; }
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    const char *p = "/org/freedesktop/plymouthd";
    memcpy(addr.sun_path + 1, p, strlen(p));
    socklen_t len = 2 + 1 + strlen(p);
    if (connect(fd, (struct sockaddr *)&addr, len) < 0) {
        perror("connect");
        close(fd);
        return -1;
    }
    return fd;
}

static int send_cmd(unsigned char cmd, const unsigned char *arg, int alen) {
    int fd = connect_ply();
    if (fd < 0) return 2;
    unsigned char pkt[300];
    int n = 0;
    pkt[n++] = cmd;
    if (arg && alen > 0) {
        pkt[n++] = 2;
        pkt[n++] = (unsigned char)alen;
        memcpy(pkt + n, arg, alen);
        n += alen;
    } else {
        pkt[n++] = 0;
    }
    if (write(fd, pkt, n) != n) { perror("write"); close(fd); return 3; }
    unsigned char r = 0;
    ssize_t nr = read(fd, &r, 1);
    close(fd);
    printf("cmd 0x%02x -> resp 0x%02x (nr=%zd)\n", cmd, r, nr);
    fflush(stdout);
    return (nr == 1) ? r : -1;
}

int main(int argc, char **argv) {
    if (argc < 2) return 1;
    const char *sub = argv[1];
    if (!strcmp(sub, "wait")) {
        int fd = connect_ply();
        if (fd < 0) { printf("WAIT connect failed\n"); return 2; }
        printf("WAIT connected, blocking until daemon closes socket\n");
        fflush(stdout);
        char b[256];
        for (;;) {
            ssize_t r = read(fd, b, sizeof(b));
            if (r == 0) { printf("WAIT got EOF, exiting 0\n"); close(fd); return 0; }
            if (r < 0) { perror("wait read"); close(fd); return 3; }
        }
    }
    if (!strcmp(sub, "ping")) return send_cmd('P', NULL, 0) == 0x06 ? 0 : 1;
    if (!strcmp(sub, "show")) return send_cmd('$', NULL, 0) == 0x06 ? 0 : 1;
    if (!strcmp(sub, "quit")) return send_cmd('Q', (const unsigned char *)"\0", 1) == 0x06 ? 0 : 1;
    if (!strcmp(sub, "prog") && argc > 2) {
        char s[32];
        snprintf(s, sizeof(s), "%s", argv[2]);
        return send_cmd('u', (const unsigned char *)s, (int)strlen(s) + 1) == 0x06 ? 0 : 1;
    }
    return 1;
}

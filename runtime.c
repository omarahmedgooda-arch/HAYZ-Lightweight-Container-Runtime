#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/capability.h>
#include <net/if.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

static void fail(const char *operation)
{
    perror(operation);
    _exit(125);
}

static void write_file(const char *path, const char *value)
{
    int fd = open(path, O_WRONLY | O_CLOEXEC);
    if (fd < 0)
        fail(path);
    if (write(fd, value, strlen(value)) != (ssize_t)strlen(value))
        fail(path);
    if (close(fd) < 0)
        fail(path);
}

static void map_user(void)
{
    char map[64];
    uid_t uid = getuid();
    gid_t gid = getgid();
    if (unshare(CLONE_NEWUSER) < 0)
        fail("user namespace");
    write_file("/proc/self/setgroups", "deny\n");
    snprintf(map, sizeof(map), "0 %u 1\n", (unsigned)uid);
    write_file("/proc/self/uid_map", map);
    snprintf(map, sizeof(map), "0 %u 1\n", (unsigned)gid);
    write_file("/proc/self/gid_map", map);
}

static void setup_loopback(void)
{
    struct ifreq iface = { .ifr_name = "lo" };
    int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0 || ioctl(fd, SIOCGIFFLAGS, &iface) < 0)
        fail("read loopback flags");
    iface.ifr_flags |= IFF_UP;
    if (ioctl(fd, SIOCSIFFLAGS, &iface) < 0)
        fail("enable loopback");
    close(fd);
}

static void switch_root(const char *root)
{
    if (mount(NULL, "/", NULL, MS_REC | MS_PRIVATE, NULL) < 0)
        fail("make mounts private");
    if (mount(root, root, NULL, MS_BIND, NULL) < 0 || chdir(root) < 0)
        fail("mount rootfs");
    if (mount(NULL, ".", NULL, MS_BIND | MS_REMOUNT | MS_NODEV | MS_NOSUID, NULL) < 0)
        fail("restrict rootfs mount");
    if (mount("tmpfs", "dev", "tmpfs", MS_NOSUID | MS_NOEXEC, "mode=0755,size=64k") < 0)
        fail("mount private dev");
    const char *devices[] = { "null", "zero", "random", "urandom", "tty" };
    for (size_t index = 0; index < sizeof(devices) / sizeof(devices[0]); ++index) {
        char source[32];
        snprintf(source, sizeof(source), "/dev/%s", devices[index]);
        int fd = open(source + 1, O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600);
        if (fd < 0 || close(fd) < 0 || mount(source, source + 1, NULL, MS_BIND, NULL) < 0)
            fail(source);
    }
    if (symlink("/proc/self/fd", "dev/fd") < 0)
        fail("link dev/fd");
    /* Mount the container's /proc while the host /proc is still visible.
       In rootless mode Linux only allows a new proc mount when a full proc
       mount is already visible in this mount namespace, so this must happen
       before the old root is detached. */
    if (mount("proc", "proc", "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC | MS_RDONLY, NULL) < 0)
        fail("mount container proc");
    if (syscall(SYS_pivot_root, ".", ".") < 0 || umount2(".", MNT_DETACH) < 0 || chdir("/") < 0)
        fail("switch root");
}

static void drop_capabilities(void)
{
    struct __user_cap_header_struct header = { .version = _LINUX_CAPABILITY_VERSION_3 };
    struct __user_cap_data_struct data[2] = {{0}, {0}};
    for (int cap = 0; ; ++cap) {
        if (prctl(PR_CAPBSET_DROP, cap, 0, 0, 0) < 0) {
            if (errno == EINVAL)
                break;
            fail("drop capability bounding set");
        }
    }
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) < 0 || syscall(SYS_capset, &header, data) < 0)
        fail("drop workload privileges");
}

static int wait_for(pid_t target)
{
    for (;;) {
        int status;
        pid_t child = waitpid(-1, &status, 0);
        if (child == target)
            return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
        if (child < 0 && errno != EINTR)
            fail("waitpid");
    }
}

struct launch {
    char **argv;
    int ready;
};

static int namespace_init(void *context)
{
    const struct launch *launch = context;
    char **argv = launch->argv;
    int ready = launch->ready;
    if (sethostname(argv[3], strlen(argv[3])) < 0)
        fail("set hostname");
    setup_loopback();
    switch_root(argv[2]);
    drop_capabilities();
    pid_t workload = fork();
    if (workload < 0)
        fail("fork workload");
    if (workload) {
        close(ready);
        return wait_for(workload);
    }

    if (isatty(STDIN_FILENO) && (setsid() < 0 || ioctl(STDIN_FILENO, TIOCSCTTY, 0) < 0))
        fail("set controlling terminal");
    if (clearenv() < 0 || setenv("PATH", "/bin", 1) < 0 ||
        setenv("HOME", "/", 1) < 0 || setenv("TERM", "dumb", 1) < 0)
        fail("set workload environment");
    if (write(ready, "1", 1) != 1)
        fail("signal workload readiness");
    execvp(argv[6], &argv[6]);
    int exec_error = errno;
    if (write(ready, "0", 1) < 0)
        fail("signal exec failure");
    fprintf(stderr, "exec %s: %s\n", argv[6], strerror(exec_error));
    return 125;
}

int main(int argc, char **argv)
{
    if (argc < 7 || (strcmp(argv[1], "rootful") && strcmp(argv[1], "rootless"))) {
        fprintf(stderr, "usage: hayz-runtime MODE ROOT HOSTNAME CGROUP.PROCS READY_FD COMMAND [ARG...]\n");
        return 125;
    }
    if (!strcmp(argv[1], "rootful") && geteuid() != 0) {
        fprintf(stderr, "rootful mode requires root\n");
        return 125;
    }
    struct launch launch = { .argv = argv, .ready = atoi(argv[5]) };
    if (launch.ready < 3 || fcntl(launch.ready, F_SETFD, FD_CLOEXEC) < 0)
        fail("readiness descriptor");
    char pid[32];
    snprintf(pid, sizeof(pid), "%ld\n", (long)getpid());
    write_file(argv[4], pid);
    if (!strcmp(argv[1], "rootless"))
        map_user();

    const size_t stack_size = 1024 * 1024;
    long page_size = sysconf(_SC_PAGESIZE);
    if (page_size <= 0)
        fail("get page size");
    size_t mapping_size = stack_size + (size_t)page_size;
    char *stack = mmap(NULL, mapping_size, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (stack == MAP_FAILED || mprotect(stack + page_size, stack_size, PROT_READ | PROT_WRITE) < 0)
        fail("allocate namespace init stack");
    int flags = CLONE_NEWPID | CLONE_NEWNS | CLONE_NEWUTS | CLONE_NEWNET | CLONE_NEWIPC | SIGCHLD;
    pid_t init = clone(namespace_init, stack + mapping_size, flags, &launch);
    if (init < 0)
        fail("clone namespace init");
    munmap(stack, mapping_size);
    close(launch.ready);
    return wait_for(init);
}

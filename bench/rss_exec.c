#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

/* Linux exec can preserve high-water RSS from the previous image. Fork the
 * measured program from this fresh, small image, not the Python coordinator. */
int main(int argc, char **argv)
{
    if (argc < 3) return 125;
    const int receipt = atoi(argv[1]);
    if (receipt < 3 || fcntl(receipt, F_SETFD, FD_CLOEXEC) == -1) {
        perror("set RSS receipt close-on-exec");
        return 125;
    }
    const pid_t launcher = getpid();
    const pid_t child = fork();
    if (child == -1) {
        perror("fork benchmark child");
        return 125;
    }
    if (child == 0) {
        /* Match Python's kill-on-timeout behavior even though the measured
         * program is now its grandchild. Check the fork/prctl race as well. */
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) == -1 || getppid() != launcher)
            _exit(125);
        execvp(argv[2], argv + 2);
        perror(argv[2]);
        _exit(127);
    }
    close(STDIN_FILENO);
    close(STDOUT_FILENO);
    /* Keep stderr for this launcher's own failures. stdin/stdout belongs to
     * the measured program, so a failed MCP child produces EOF immediately. */
    int status;
    struct rusage usage;
    pid_t waited;
    do {
        waited = wait4(child, &status, 0, &usage);
    } while (waited < 0 && errno == EINTR);
    if (waited < 0 || dprintf(receipt, "%ld\n", usage.ru_maxrss) < 0) {
        perror("write benchmark RSS");
        return 125;
    }
    if (WIFEXITED(status)) return WEXITSTATUS(status);
    if (WIFSIGNALED(status)) return 128 + WTERMSIG(status);
    return 125;
}

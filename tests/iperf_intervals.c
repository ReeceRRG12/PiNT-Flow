/* Exercise the actual stats callback without sockets or timing assumptions.
 * GNU ld wraps the clock read just after the interval byte snapshot. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "iperf.h"
#include "iperf_api.h"

static struct iperf_stream stream;
static unsigned tick;

static void datagram(void)
{
    struct iperf_stream_result *r = stream.result;
    if (stream.sender) {
        r->bytes_sent += 1200;
        r->bytes_sent_this_interval += 1200;
    } else {
        r->bytes_received += 1200;
        r->bytes_received_this_interval += 1200;
    }
    stream.packet_count++;
}

int __wrap_iperf_time_now(struct iperf_time *now)
{
    now->secs = ++tick;
    now->usecs = 0;
    if (tick == 1)
        datagram();
    return 0;
}

static int check(int sender, unsigned expected)
{
    struct protocol udp = {.id = Pudp};
    struct iperf_test test = {.protocol = &udp, .role = 'c'};
    struct iperf_stream_result result = {0};
    stream = (struct iperf_stream){.test = &test, .result = &result, .sender = sender};
    SLIST_INIT(&test.streams);
    SLIST_INSERT_HEAD(&test.streams, &stream, streams);
    TAILQ_INIT(&result.interval_results);
    tick = 0;
    unsigned sampled = 0, packets = 0;
    for (int i = 0; i < 2; i++) {
        datagram();
        iperf_stats_callback(&test);
        struct iperf_interval_results *row = TAILQ_FIRST(&result.interval_results);
        if (!row)
            return 1;
        sampled += row->bytes_transferred;
        packets += row->interval_packet_count;
    }
    unsigned final = sender ? result.bytes_sent : result.bytes_received;
    printf("UDP %s: intervals %u B, final %u B, %u packets\n",
           sender ? "sender" : "receiver", sampled, final, packets);
    free(TAILQ_FIRST(&result.interval_results));
    return tick != 2 || packets != 3 || final != 3600 || sampled != expected;
}

int main(int argc, char **argv)
{
    if (argc != 2)
        return 1;
    unsigned expected = strcmp(argv[1], "upstream") == 0 ? 2400 : 3600;
    return check(0, expected) || check(1, expected);
}

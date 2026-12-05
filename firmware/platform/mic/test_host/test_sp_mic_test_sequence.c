#include <assert.h>

#include "sp_mic_test_sequence.h"

static void test_rollover_and_gapped_chunks(void)
{
    sp_mic_test_sequence_t st = {0};
    sp_mic_test_check(&st, 0, sp_mic_test_payload(0, SP_MIC_TEST_FRAME_MASK), 1);
    sp_mic_test_check(&st, 0, sp_mic_test_payload(0, 0), 2);
    assert(st.first_error == SP_MIC_TEST_NO_ERROR);
    sp_mic_test_check(&st, 0, sp_mic_test_payload(0, 2), 2);
    assert(st.missing == 1 && st.first_error == SP_MIC_TEST_GAP);
    assert(st.first_expected == 1 && st.first_attempt == 2 && st.first_ordinal == 2);
    assert(st.first_payload == sp_mic_test_payload(0, 2));

    sp_mic_test_check(&st, 0, sp_mic_test_payload(0, 1), 3);
    sp_mic_test_check(&st, 0, sp_mic_test_payload(0, 1), 3);
    sp_mic_test_check(&st, 0, sp_mic_test_payload(0, 2), 3);
    sp_mic_test_check(&st, 0, sp_mic_test_payload(0, 3), 3);
    assert(st.missing == 1 && st.reordered == 1 && st.duplicates == 2);
    assert(st.latest == 3 && st.first_error == SP_MIC_TEST_GAP);
}

static void test_channels_and_phase(void)
{
    sp_mic_test_sequence_t st = {0};
    sp_mic_test_check(&st, 2, sp_mic_test_payload(3, 10), 1);
    assert(st.channel_errors == 1 && !st.started);
    assert(st.first_error == SP_MIC_TEST_CHANNEL && st.first_expected == UINT32_MAX);
    sp_mic_test_check(&st, 2, UINT32_MAX, 1);
    assert(st.format_errors == 1 && st.first_error == SP_MIC_TEST_CHANNEL);

    sp_mic_test_sequence_t aligned = {0};
    sp_mic_test_check(&aligned, 2, sp_mic_test_payload(2, 9), 1);
    sp_mic_test_align(&aligned, sp_mic_test_payload(0, 9), sp_mic_test_payload(2, 9), 1);
    sp_mic_test_check(&aligned, 2, sp_mic_test_payload(2, 10), 2);
    sp_mic_test_align(&aligned, sp_mic_test_payload(0, 11), sp_mic_test_payload(2, 10), 2);
    assert(aligned.alignment_errors == 1 && aligned.first_error == SP_MIC_TEST_ALIGNMENT);
    assert(aligned.first_expected == 11 && aligned.first_ordinal == 1);
}

int main(void)
{
    test_rollover_and_gapped_chunks();
    test_channels_and_phase();
    return 0;
}

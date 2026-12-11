defmodule Alchemy.TraceTest do
  use ExUnit.Case, async: true
  alias Alchemy.Trace

  defp commit(seq, attempt),
    do: %{"seq" => seq, "attempt" => attempt, "event" => "committed", "operation_id" => "alpha"}

  defp check(events), do: Trace.investigate("source", %{"events" => events})

  test "reports a pair once, retaining exact source references" do
    assert {:ok,
            %{
              "findings" => [
                %{"evidence" => [%{"source_id" => "source", "seq" => 1}, %{"seq" => 3}]}
              ],
              "gaps" => [%{"from" => 2, "to" => 2}]
            }} = check([commit(1, 1), commit(3, 2), commit(4, 3)])
  end

  test "one attempt or two unrelated keys do not imply duplicate effects" do
    assert {:ok, %{"findings" => []}} = check([commit(1, 1), commit(2, 1)])

    assert {:ok, %{"findings" => []}} =
             check([commit(1, 1), Map.put(commit(2, 2), "operation_id", "beta")])
  end

  test "deduplicated retry is not a commit" do
    assert {:ok, %{"findings" => []}} =
             check([commit(1, 1), Map.put(commit(2, 2), "event", "deduplicated")])
  end

  test "refuses out of order, extra fields, and unknown events" do
    for rows <- [
          [],
          [commit(1, 1), commit(1, 2)],
          [commit(2, 1), commit(1, 2)],
          [Map.put(commit(1, 1), "body", "redact")],
          [Map.put(commit(1, 1), "event", "wat")]
        ] do
      assert {:error, :invalid_trace} = check(rows)
    end
  end

  test "sequence numbers and attempts must fit the safe integer range" do
    max = 9_007_199_254_740_991
    last_gap_tick = max - 1

    assert {:ok, %{"gaps" => [%{"from" => 1, "to" => ^last_gap_tick}]}} =
             check([commit(max, max)])

    assert {:error, :invalid_trace} = check([commit(max + 1, 1)])
    assert {:error, :invalid_trace} = check([commit(1, max + 1)])
  end
end

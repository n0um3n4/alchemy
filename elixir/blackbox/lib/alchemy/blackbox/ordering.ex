defmodule Alchemy.Blackbox.Ordering do
  @moduledoc false

  def interval(row, clock_error) do
    event = if row["event_ns"], do: String.to_integer(row["event_ns"])

    identity =
      if row["kind"] == "span",
        do: {row["trace_id"], row["span_id"]},
        else: {:log, row["ordinal"]}

    parent = if row["parent_span_id"], do: {row["trace_id"], row["parent_span_id"]}

    %{
      id: identity,
      parent: parent,
      earliest: if(event, do: event - clock_error),
      latest: if(event, do: event + clock_error)
    }
  end

  def compare(left, right, sequence_edges) do
    forward = precedes?(left, right, sequence_edges)
    reverse = precedes?(right, left, sequence_edges)

    case {forward, reverse} do
      {true, true} -> %{"ordering" => "conflict", "gap" => "inconsistent_sequence"}
      {true, false} -> %{"ordering" => "before"}
      {false, true} -> %{"ordering" => "after"}
      {false, false} -> %{"ordering" => "incomparable"}
    end
  end

  defp precedes?(left, right, sequence_edges) do
    {left.id, right.id} in sequence_edges or left.id == right.parent or
      (is_integer(left.latest) and is_integer(right.earliest) and left.latest < right.earliest)
  end
end

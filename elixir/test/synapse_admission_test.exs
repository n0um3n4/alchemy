defmodule Alchemy.Synapse.AdmissionTest do
  use ExUnit.Case, async: true

  alias Alchemy.Synapse.Admission

  @scope {"workspace_a", "actor_a"}
  @args %{
    "profile" => "investigate_failure",
    "input_id" => "art_source",
    "request_key" => "req_demo_1"
  }

  test "new submissions pin the installed profile revision" do
    assert {:ok, request} = Admission.parse(@scope, @args)
    assert {{"workspace_a", "actor_a"}, "req_demo_1"} = Admission.lookup_key(request)
    assert {:new, 1} = Admission.decide(request, nil, %{"investigate_failure" => 1})
    assert {:error, :unknown_profile} = Admission.decide(request, nil, %{})
  end

  test "retries resolve to the original run across profile revisions" do
    assert {:ok, request} = Admission.parse(@scope, @args)

    assert {:ok, retry_request} =
             Admission.parse(@scope, Map.new(Enum.reverse(Enum.to_list(@args))))

    previous = {request, "run_1"}

    assert {:replay, "run_1"} =
             Admission.decide(retry_request, previous, %{"investigate_failure" => 2})

    for {field, replacement} <- [{"input_id", "art_source_fixed"}, {"profile", "other"}] do
      assert {:ok, changed} = Admission.parse(@scope, Map.put(@args, field, replacement))
      assert {:error, :conflict} = Admission.decide(changed, previous, %{})
    end
  end

  test "a prior record from another workspace or actor cannot be replayed" do
    assert {:ok, request} = Admission.parse(@scope, @args)

    for scope <- [{"workspace_b", "actor_a"}, {"workspace_a", "actor_b"}] do
      assert {:ok, other} = Admission.parse(scope, @args)
      assert {:error, :invalid_prior_record} = Admission.decide(request, {other, "run_1"}, %{})
    end
  end

  test "rejects extra keys and values outside the opaque ID format" do
    for args <- [
          Map.put(@args, "workspace", "workspace_b"),
          Map.delete(@args, "request_key"),
          %{@args | "input_id" => "../art_source"},
          %{@args | "input_id" => "art_source\n"},
          %{@args | "input_id" => String.duplicate("a", 65)},
          %{@args | "input_id" => nil}
        ] do
      assert {:error, :invalid_input} = Admission.parse(@scope, args)
    end
  end
end

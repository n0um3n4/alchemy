defmodule Alchemy.Synapse.Admission do
  @moduledoc """
  Pure SYN-1.1 submission decisions for a trusted caller scope.

  The caller must authorize the input reference and perform the scoped lookup
  and insertion in one transaction. A new decision describes what to persist.
  """

  @id ~r/\A[A-Za-z0-9_-]{1,64}\z/

  @enforce_keys [:scope, :profile, :input_id, :request_key]
  defstruct @enforce_keys

  @type scope :: {workspace_id :: String.t(), actor_id :: String.t()}
  @type t :: %__MODULE__{
          scope: scope(),
          profile: String.t(),
          input_id: String.t(),
          request_key: String.t()
        }
  @type previous :: {t(), run_id :: String.t()} | nil

  @spec parse(scope(), map()) :: {:ok, t()} | {:error, :invalid_input}
  def parse(
        {workspace, actor} = scope,
        %{"profile" => profile, "input_id" => input_id, "request_key" => request_key} = args
      )
      when map_size(args) == 3 do
    if Enum.all?([workspace, actor, profile, input_id, request_key], &valid_id?/1) do
      {:ok,
       %__MODULE__{scope: scope, profile: profile, input_id: input_id, request_key: request_key}}
    else
      {:error, :invalid_input}
    end
  end

  def parse(_, _), do: {:error, :invalid_input}

  @spec lookup_key(t()) :: {scope(), String.t()}
  def lookup_key(%__MODULE__{scope: scope, request_key: key}), do: {scope, key}

  @spec decide(t(), previous(), %{String.t() => pos_integer()}) ::
          {:new, pos_integer()}
          | {:replay, String.t()}
          | {:error, :unknown_profile | :conflict | :invalid_prior_record}
  def decide(%__MODULE__{} = request, previous, profiles) do
    case previous do
      nil ->
        case Map.fetch(profiles, request.profile) do
          {:ok, revision} when is_integer(revision) and revision > 0 -> {:new, revision}
          _ -> {:error, :unknown_profile}
        end

      {^request, run_id} ->
        if valid_id?(run_id), do: {:replay, run_id}, else: {:error, :invalid_prior_record}

      {%__MODULE__{} = stored, _run_id} ->
        if lookup_key(stored) == lookup_key(request),
          do: {:error, :conflict},
          else: {:error, :invalid_prior_record}

      _ ->
        {:error, :invalid_prior_record}
    end
  end

  defp valid_id?(value),
    do: is_binary(value) and byte_size(value) <= 64 and Regex.match?(@id, value)
end

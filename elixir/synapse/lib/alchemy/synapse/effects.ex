defmodule Alchemy.Synapse.Effects do
  @moduledoc false
  alias Alchemy.Synapse.Ledger

  def apply(conn, run, step, input, policy, destination) when is_function(destination, 3) do
    with {:ok, key, attempt} <- Ledger.intent(conn, run, step, policy) do
      intent = %{key: key, attempt: attempt, generation: run.generation, policy: policy}

      case destination.(conn, intent, input) do
        {:ok, output} ->
          {:ok, output}

        {:error, :deadline} when policy == :deduplicated ->
          with :ok <- Ledger.retry_effect(conn, run, step),
               :ok <- wait(key, attempt),
               :ok <- Ledger.start_step(conn, run, step) do
            apply(conn, run, step, input, policy, destination)
          end

        {:error, _} = error ->
          error
      end
    end
  end

  def apply(_, _, _, _, _, _), do: {:error, :unregistered_tool}

  def deliver(conn, intent, %{observed: observed}) do
    key = intent.key

    delivery_key =
      case intent.policy do
        :deduplicated -> key
        :unprotected -> "#{key}/#{intent.generation}/#{intent.attempt}"
      end

    with {:ok, _} <-
           Postgrex.query(
             conn,
             """
             INSERT INTO synapse_synthetic_effects (delivery_key, operation_key, observed)
             VALUES ($1, $2, $3) ON CONFLICT DO NOTHING
             """,
             [delivery_key, key, observed],
             timeout: 2_000
           ),
         {:ok, %{rows: [[^observed]]}} <-
           Postgrex.query(
             conn,
             """
             SELECT observed FROM synapse_synthetic_effects WHERE delivery_key = $1 AND operation_key = $2
             """,
             [delivery_key, key],
             timeout: 2_000
           ) do
      {:ok, %{role: "count", value: observed}}
    else
      _ -> {:error, :deadline}
    end
  catch
    :exit, _ -> {:error, :deadline}
  end

  defp wait(key, attempt) do
    Process.sleep(Integer.pow(2, attempt) * 20 + :erlang.phash2(key, 17))
    :ok
  end
end

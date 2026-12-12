defmodule Alchemy.Ackcident.Cli do
  @moduledoc false

  import Bitwise
  require Logger
  alias Alchemy.Ackcident.{Lab, Ledger}

  def main(args) do
    Logger.configure(level: :none)

    case run(args) do
      {:ok, acknowledged} ->
        emit(%{type: "finished", acknowledged: acknowledged})

      {:error, code} when code in [:conflict, :invalid_input, :unavailable_lab] ->
        emit(%{type: "failed", code: code})

      _ ->
        emit(%{type: "failed", code: :unavailable_lab})
    end
  end

  defp run([socket, run_id, scenario, variant]) do
    with :absolute <- Path.type(socket),
         {:ok, %File.Stat{type: :directory, mode: mode}} when (mode &&& 0o077) == 0 <-
           File.lstat(socket),
         {:ok, writer} <- Ledger.connect(socket, :worker),
         {:ok, observer} <- Ledger.connect(socket, :observer),
         {:ok, supervisor} <- Task.Supervisor.start_link(max_children: 1) do
      Lab.run(
        %{writer: writer, observer: observer, supervisor: supervisor},
        run_id,
        scenario,
        variant,
        &emit/1
      )
    else
      _ -> {:error, :unavailable_lab}
    end
  end

  defp run(_), do: {:error, :invalid_input}

  defp emit(record), do: IO.puts(JSON.encode!(record))
end

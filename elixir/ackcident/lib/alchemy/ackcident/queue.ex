defmodule Alchemy.Ackcident.Queue do
  @moduledoc false

  alias AMQP.{Basic, Channel, Confirm, Connection}

  @timeout 1_500

  def with_queue(port, run_id, work, cleanup_failed \\ fn -> :ok end)
  def with_queue(nil, _run_id, work, _cleanup_failed), do: work.(:otp)

  def with_queue(port, run_id, work, cleanup_failed) when port in 1024..65_535 do
    case Connection.open(
           host: "127.0.0.1",
           port: port,
           virtual_host: "alchemy_ack_lab",
           connection_timeout: @timeout,
           heartbeat: 5
         ) do
      {:ok, connection} ->
        try do
          with {:ok, producer} <- Channel.open(connection),
               {:ok, %{queue: name}} <- AMQP.Queue.declare(producer, "", exclusive: true),
               :ok <- Confirm.select(producer) do
            work.(%{connection: connection, producer: producer, name: name, order: run_id})
          else
            _ -> {:error, :unavailable_lab}
          end
        after
          if close(connection.pid, fn -> Connection.close(connection, @timeout) end) != :ok,
            do: cleanup_failed.()
        end

      _ ->
        {:error, :unavailable_lab}
    end
  end

  def publish_order(:otp), do: :ok
  def publish_order(queue), do: publish(queue, queue.order)

  def open_attempt(:otp), do: {:ok, :otp}
  def open_attempt(queue), do: Channel.open(queue.connection)

  def close_attempt(:otp), do: :ok
  def close_attempt(channel), do: close(channel.pid, fn -> Channel.close(channel) end)

  def take(:otp, :otp, _attempt), do: {:ok, :otp}

  def take(queue, channel, attempt) do
    with :ok <- Basic.qos(channel, prefetch_count: 1),
         {:ok, consumer} <- Basic.consume(channel, queue.name, self(), no_ack: false) do
      receive_message(queue.order, consumer, attempt > 1)
    end
  end

  def acknowledge(:otp, :otp, :otp), do: :ok

  def acknowledge(queue, channel, delivery) do
    proof = "credit_#{queue.order}"

    with :ok <- Basic.ack(channel, delivery.delivery_tag),
         :ok <- publish(queue, proof),
         {:ok, credit} <- receive_message(proof, delivery.consumer_tag, false) do
      Basic.ack(channel, credit.delivery_tag)
    end
  end

  defp publish(queue, message) do
    with :ok <-
           Basic.publish(queue.producer, "", queue.name, message,
             message_id: message,
             mandatory: true
           ),
         true <- Confirm.wait_for_confirms(queue.producer, {@timeout, :millisecond}) do
      :ok
    else
      _ -> {:error, :unavailable_lab}
    end
  end

  defp receive_message(message, consumer, redelivered) do
    receive do
      {:basic_deliver, ^message,
       %{consumer_tag: ^consumer, message_id: ^message, redelivered: ^redelivered} = delivery} ->
        {:ok, delivery}

      {:basic_deliver, _, _} ->
        {:error, :unexpected_delivery}

      {:basic_cancel, %{consumer_tag: ^consumer}} ->
        {:error, :unavailable_lab}
    after
      @timeout -> {:error, :unavailable_lab}
    end
  end

  defp close(pid, action) do
    monitor = Process.monitor(pid)

    try do
      with :ok <- action.() do
        receive do
          {:DOWN, ^monitor, :process, ^pid, _} -> :ok
        after
          @timeout -> {:error, :unavailable_lab}
        end
      end
    catch
      :exit, _ -> {:error, :unavailable_lab}
    after
      Process.demonitor(monitor, [:flush])
    end
  end
end

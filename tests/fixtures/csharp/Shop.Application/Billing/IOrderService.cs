namespace Shop.Application.Billing;

public interface IOrderService
{
    Task ListAsync();
}

public class LedgerOrderService : IOrderService
{
    public Task ListAsync() => throw new InvalidOperationException("Wrong namespace");
}

using MediatR;
using Shop.Application.Orders;

namespace Shop.Api.Graph;

public class Mutation
{
    [Authorize(Policy = "Refunds")]
    public Task<Guid> CancelOrder(CancelOrder input, IMediator mediator) => mediator.Send(input);
}

public static class Billing
{
    [Mutation]
    public static Task Pay(Guid id) => Task.CompletedTask;
}

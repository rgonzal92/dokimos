using FluentValidation;
using MediatR;

namespace Shop.Application.Orders;

public record CancelOrder(Guid Id, string Reason) : IRequest<Guid>;

public class CancelOrderValidator : AbstractValidator<CancelOrder>
{
    public CancelOrderValidator()
    {
        RuleFor(x => x.Reason).MinimumLength(5);
    }
}

public class CancelOrderHandler : IRequestHandler<CancelOrder, Guid>
{
    public Task<Guid> Handle(CancelOrder request, CancellationToken token) => Task.FromResult(request.Id);
}

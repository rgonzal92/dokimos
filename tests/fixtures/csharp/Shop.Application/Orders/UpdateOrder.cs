using FluentValidation;

namespace Shop.Application.Orders;

public record UpdateOrder([Required] string Reference, decimal Total);

public class UpdateOrderValidator : AbstractValidator<UpdateOrder>
{
    public UpdateOrderValidator()
    {
        RuleFor(x => x.Reference).NotEmpty().MaximumLength(20);
    }
}
